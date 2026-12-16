import json
import html
import os
import re
import asyncio
import logging
import sys
from concurrent.futures import ThreadPoolExecutor

from deps import bootstrap
bootstrap()

from aiogram import Bot, Dispatcher, types, F
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import CommandStart, Command, StateFilter
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, FSInputFile
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.markdown import hlink
from yt_dlp import YoutubeDL

logging.basicConfig(level=logging.INFO)

# ==================== НАСТРОЙКА ТОКЕНА ПРЯМО ====================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.join(BASE_DIR, "token.txt")

if not os.path.exists(TOKEN_FILE):
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        f.write("ВАШ_ТОКЕН_ТЕЛЕГРАМ_БОТА")
    logging.error(f"❌ Файл {TOKEN_FILE} не найден! Я создал его, вставьте туда токен и перезапустите бота.")
    sys.exit(1)

with open(TOKEN_FILE, "r", encoding="utf-8") as f:
    BOT_TOKEN = f.read().strip()

if BOT_TOKEN == "ВАШ_ТОКЕН_ТЕЛЕГРАМ_БОТА" or not BOT_TOKEN:
    logging.error(f"❌ Вы не указали токен бота в файле {TOKEN_FILE}!")
    sys.exit(1)
# ======================================================================

DOWNLOAD_DIR = "downloads"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

# Включаем HTML-поformatting для красивого отображения ссылок
bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
dp = Dispatcher()

thread_pool = ThreadPoolExecutor(max_workers=5)
SENT_LOG_FILE = os.path.join(BASE_DIR, "sent_messages.json")

def load_sent_log() -> list[tuple[int, int]]:
    if not os.path.exists(SENT_LOG_FILE):
        return []
    try:
        with open(SENT_LOG_FILE, "r", encoding="utf-8") as f:
            return [tuple(item) for item in json.load(f)]
    except (ValueError, TypeError):
        logging.error("❌ Не удалось прочитать sent_messages.json, список начат заново.")
        return []

def save_sent_log():
    with open(SENT_LOG_FILE, "w", encoding="utf-8") as f:
        json.dump(sent_messages_log, f)

sent_messages_log = load_sent_log()


TG_MAX_LEN = 4096
pending_parts: dict[int, list[str]] = {}

async def get_full_text(message: types.Message) -> str | None:
    """Склеивает части сообщения, которые Telegram разбил по лимиту.
    Возвращает полный текст, либо None, если это часть, которую обработает другой хендлер."""
    chat_id = message.chat.id
    text = message.text

    # Продолжение уже ждущего сообщения: добавляем и выходим
    if chat_id in pending_parts:
        parts = pending_parts[chat_id]
        sep = "" if len(parts[-1]) == TG_MAX_LEN else "\n"
        parts.append(sep + text)
        return None

    # Обычное короткое сообщение
    if len(text) < TG_MAX_LEN:
        return text

    # Первая часть длинного сообщения: ждём продолжения
    parts = [text]
    pending_parts[chat_id] = parts
    while True:
        seen = len(parts)
        await asyncio.sleep(1.5)
        if len(parts) == seen:  # за полторы секунды новых частей не пришло
            pending_parts.pop(chat_id, None)
            return "".join(parts)

def extract_urls(text: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r'https?://.+?(?=https?://|\s|$)', text)))


HTTP_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.5',
}
EXTRACTOR_ARGS = {}

class BotModes(StatesGroup):
    video_mode = State()
    audio_mode = State()

video_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="/v"), KeyboardButton(text="/m")],
        [KeyboardButton(text="🧹 Очистить чат бота")]
    ],
    resize_keyboard=True,
    input_field_placeholder="📹 Сейчас включен РЕЖИМ ВИДЕО..."
)

audio_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="/v"), KeyboardButton(text="/m")],
        [KeyboardButton(text="🧹 Очистить чат бота")]
    ],
    resize_keyboard=True,
    input_field_placeholder="🎵 Сейчас включен РЕЖИМ MP3..."
)

def register_msg(msg: types.Message):
    if msg:
        sent_messages_log.append((msg.chat.id, msg.message_id))
        save_sent_log()

DELIVERY_COUNTER_FILE = os.path.join(BASE_DIR, "delivery_counter.txt")

def next_delivery_id() -> int:
    last = 0
    if os.path.exists(DELIVERY_COUNTER_FILE):
        try:
            with open(DELIVERY_COUNTER_FILE, "r", encoding="utf-8") as f:
                last = int(f.read().strip() or 0)
        except ValueError:
            last = 0
    new_id = last + 1
    with open(DELIVERY_COUNTER_FILE, "w", encoding="utf-8") as f:
        f.write(str(new_id))
    return new_id


@dp.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext):
    await state.set_state(BotModes.video_mode)
    res = await message.answer(
        "👋 Привет! Я быстрый асинхронный загрузчик.\n\n"
        "🟢 Режим: Видео\n"
        "📹 `/v` — Видео | 🎵 `/m` — MP3\n"
        "🧹 Нажмите кнопку ниже, чтобы удалить отправленные мной медиафайлы.",
        reply_markup=video_keyboard
    )
    register_msg(res)

@dp.message(Command("v"))
async def switch_to_video(message: types.Message, state: FSMContext):
    await state.set_state(BotModes.video_mode)
    res = await message.answer("📹 Режим скачивания video активен.", reply_markup=video_keyboard)
    register_msg(res)

@dp.message(Command("m"))
async def switch_to_audio(message: types.Message, state: FSMContext):
    await state.set_state(BotModes.audio_mode)
    res = await message.answer("🎵 Режим скачивания MP3 активен.", reply_markup=audio_keyboard)
    register_msg(res)

@dp.message(F.text == "🧹 Очистить чат бота")
@dp.message(Command("clear"))
async def clear_bot_chat(message: types.Message):
    if not sent_messages_log:
        await message.answer("Чистить нечего, история отправленных файлов пуста! 👍")
        return

    status = await message.answer("🧹 Начинаю удаление медиафайлов из чата...")
    deleted_count = 0
    
    for chat_id, msg_id in reversed(sent_messages_log):
        try:
            await bot.delete_message(chat_id=chat_id, message_id=msg_id)
            deleted_count += 1
        except Exception:
            pass

    sent_messages_log.clear()
    save_sent_log()
    await status.edit_text(f"✨ Готово! Удалено сообщений: {deleted_count}. Чат очищен.")
    await asyncio.sleep(5)
    try:
        await status.delete()
        await message.delete()
    except Exception:
        pass

# --- АСИНХРОННАЯ ФУНКЦИЯ-ОБРАБОТЧИК ОДНОГО ВИДЕО ---
async def process_single_video(message: types.Message, url: str, index: int, total: int, attempt: int = 1, max_attempts: int = 3) -> bool | str:
    status_message = await message.answer(f"⏳ [{index}/{total}] Начинаю загрузку видео...")
    register_msg(status_message)
    filename = None
    try:
        ydl_opts = {
            'format_sort': ['res:720', 'ext:mp4:m4a'],
            'merge_output_format': 'mp4',
            'outtmpl': os.path.join(DOWNLOAD_DIR, f'%(id)s_video_{index}.%(ext)s'),
            'max_filesize': 50 * 1024 * 1024,
            'quiet': True,
            'nocheckcertificate': True,
            'page_agnostic': True,
            'http_headers': HTTP_HEADERS,
            'extractor_args': EXTRACTOR_ARGS,
        }

        loop = asyncio.get_running_loop()

        def download():
            with YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                return ydl.prepare_filename(info)

        filename = await loop.run_in_executor(thread_pool, download)

        if not os.path.exists(filename):
            base, _ = os.path.splitext(filename)
            filename = base + ".mp4"

        await status_message.edit_text(f"📤 [{index}/{total}] Отправляю файл в Telegram...")

        caption = f"Видео #{index}\n{html.escape(url)}"
        res_video = await message.answer_video(video=FSInputFile(filename), caption=caption)
        register_msg(res_video)

        try:
            await status_message.delete()
        except Exception:
            pass

        return True

    except Exception as e:
        logging.error(f"❌ Ошибка (Видео) {url}: {e}")
        error_text = str(e)
        is_too_large = "File is larger than max-filesize" in error_text

        # В первых попытках ошибку не показываем: удаляем статус и возвращаем результат для повтора
        if attempt < max_attempts:
            try:
                await status_message.delete()
            except Exception:
                pass
            return "permanent" if is_too_large else False

        # В последней попытке ошибка остаётся в чате
        if "HTTP Error 403" in error_text:
            await status_message.edit_text(
                f"❌ <b>Ошибка 403 (Ограничение YouTube)</b>\n"
                f"Не удалось скачать видео #{index}.\n\n"
                f"Ссылка:\n<code>{html.escape(url)}</code>"
            )
        elif is_too_large:
            await status_message.edit_text(
                f"❌ <b>Файл слишком большой (более 50 МБ)</b>\n"
                f"Не удалось скачать видео #{index}.\n\n"
                f"Ссылка:\n<code>{html.escape(url)}</code>"
            )
            return "permanent"
        else:
            await status_message.edit_text(
                f"❌ <b>Ошибка скачивания видео #{index}</b>\n"
                f"Проверьте ссылку или попробуйте позже.\n\n"
                f"Ссылка:\n<code>{html.escape(url)}</code>"
            )
        return False

    finally:
        if filename and os.path.exists(filename):
            try:
                os.remove(filename)
            except Exception:
                pass




# --- АСИНХРОННАЯ ФУНКЦИЯ-ОБРАБОТЧИК ОДНОГО АУДИО ---
async def process_single_audio(message: types.Message, url: str, index: int, total: int):
    status_message = await message.answer(f"⏳ [{index}/{total}] Извлекаю аудио...")
    register_msg(status_message)
    filename = None
    try:
        ydl_opts = {
            'format': 'bestaudio/best',
            'outtmpl': os.path.join(DOWNLOAD_DIR, f'%(id)s_audio_{index}.%(ext)s'),
            'quiet': True,
            'nocheckcertificate': True,
            'page_agnostic': True,
            'http_headers': HTTP_HEADERS,
            'extractor_args': EXTRACTOR_ARGS,
            'postprocessors': [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'mp3',
                'preferredquality': '192',
            }],
        }

        loop = asyncio.get_running_loop()
        
        def download():
            with YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                filename = ydl.prepare_filename(info)
                base, _ = os.path.splitext(filename)
                return base + ".mp3"

        filename = await loop.run_in_executor(thread_pool, download)

        await status_message.edit_text(f"📤 [{index}/{total}] Отправляю MP3...")
        res_audio = await message.answer_audio(audio=FSInputFile(filename), caption=f"Аудио #{index}")
        register_msg(res_audio)
        await status_message.delete()

    except Exception as e:
        logging.error(f"❌ Ошибка (Аудио) {url}: {e}")
        pretty_url = hlink(f"аудио #{index}", url)
        
        if "HTTP Error 403" in str(e):
            await status_message.edit_text(f"❌ <b>Ошибка 403 (Ограничение YouTube)</b>\nНе удалось извлечь {pretty_url}")
        else:
            await status_message.edit_text(f"❌ Ошибка скачивания {pretty_url}.")
    finally:
        if filename and os.path.exists(filename):
            os.remove(filename)


async def send_checklist(message: types.Message, urls: list[str], delivered: set[str], delivery_id: int, failed_permanently: set[str] | None = None):
    if failed_permanently is None:
        failed_permanently = set()

    lines = [f"📋 <b>Проверка доставки</b> #проверка_{delivery_id}"]
    for i, url in enumerate(urls, start=1):
        if url in delivered:
            mark = "✅"
        elif url in failed_permanently:
            mark = "⛔"
        else:
            mark = "❌"
        lines.append(f"{mark} #{i} <code>{html.escape(url)}</code>")

    missing = len(urls) - len(delivered)
    lines.append("")
    lines.append("🎉 Все файлы на месте!" if missing == 0 else f"⚠️ Не удалось получить: {missing}")

    res = await message.answer("\n".join(lines))
    register_msg(res)



async def run_with_verification(message: types.Message, urls: list[str], attempts: int = 3):
    total = len(urls)
    delivered: set[str] = set()
    failed_permanently: set[str] = set()
    pending = list(enumerate(urls, start=1))

    for attempt in range(1, attempts + 1):
        if not pending:
            break
        if attempt > 1:
            retry_msg = await message.answer(
                f"🔁 Попытка {attempt}: докачиваю недостающие ({len(pending)} шт.)..."
            )
            register_msg(retry_msg)

        results = await asyncio.gather(
            *(process_single_video(message, url, i, total, attempt, attempts) for i, url in pending),
            return_exceptions=True
        )

        still_pending = []
        for (i, url), ok in zip(pending, results):
            if ok is True:
                delivered.add(url)
            elif ok == "permanent":
                failed_permanently.add(url)
            else:
                still_pending.append((i, url))
        pending = still_pending

    await send_checklist(message, urls, delivered, failed_permanently)

BATCH_SIZE = 25
chat_queues: dict[int, asyncio.Queue] = {}
chat_workers: dict[int, asyncio.Task] = {}


async def queue_worker(chat_id: int):
    queue = chat_queues[chat_id]
    while True:
        message, batch, batch_no, batches_total, delivery_id = await queue.get()
        try:
            status = await message.answer(
                f"▶️ Пачка {batch_no}/{batches_total} ({len(batch)} ссылок) запущена."
            )
            register_msg(status)
            await run_with_verification(message, batch, delivery_id)
        except Exception as e:
            logging.error(f"❌ Ошибка в очереди чата {chat_id}: {e}")
        finally:
            queue.task_done()

        # Проверка и удаление очереди выполняются без await, поэтому гонки не возникает
        if queue.empty():
            chat_workers.pop(chat_id, None)
            chat_queues.pop(chat_id, None)
            return


async def enqueue_batches(message: types.Message, urls: list[str]):
    chat_id = message.chat.id
    queue = chat_queues.setdefault(chat_id, asyncio.Queue())

    # Один номер на всю отправку: все пачки и их проверки получают один тег
    delivery_id = next_delivery_id()

    batches = [urls[i:i + BATCH_SIZE] for i in range(0, len(urls), BATCH_SIZE)]
    for no, batch in enumerate(batches, start=1):
        await queue.put((message, batch, no, len(batches), delivery_id))

    if chat_id in chat_workers:
        note = (f"📥 Добавлено в очередь: {len(urls)} ссылок ({len(batches)} пач.). "
                f"Начнутся после текущих загрузок.")
    else:
        note = f"🔍 Найдено ссылок: {len(urls)} ({len(batches)} пач. по {BATCH_SIZE}). Запускаю..."
    res = await message.answer(note)
    register_msg(res)

    if chat_id not in chat_workers:
        chat_workers[chat_id] = asyncio.create_task(queue_worker(chat_id))


async def run_with_verification(message: types.Message, urls: list[str], delivery_id: int, attempts: int = 3):
    total = len(urls)
    delivered: set[str] = set()
    failed_permanently: set[str] = set()
    pending = list(enumerate(urls, start=1))

    for attempt in range(1, attempts + 1):
        if not pending:
            break
        if attempt > 1:
            retry_msg = await message.answer(
                f"🔁 Попытка {attempt}: докачиваю недостающие ({len(pending)} шт.)..."
            )
            register_msg(retry_msg)

        results = await asyncio.gather(
            *(process_single_video(message, url, i, total, attempt, attempts) for i, url in pending),
            return_exceptions=True
        )

        still_pending = []
        for (i, url), ok in zip(pending, results):
            if ok is True:
                delivered.add(url)
            elif ok == "permanent":
                failed_permanently.add(url)
            else:
                still_pending.append((i, url))
        pending = still_pending

    await send_checklist(message, urls, delivered, delivery_id, failed_permanently)

##################################################################################
@dp.message(StateFilter(BotModes.video_mode, None), F.text)
async def handle_video_links(message: types.Message):
    if message.text.startswith('/'): return
    full_text = await get_full_text(message)
    if full_text is None:
        return
    urls = extract_urls(full_text)
    if not urls:
        await message.answer("❌ В этом режиме отправляйте только прямые ссылки на видео.")
        return

    await enqueue_batches(message, urls)





@dp.message(BotModes.audio_mode, F.text)
@dp.message(BotModes.audio_mode, F.text)
async def handle_audio_links(message: types.Message):
    if message.text.startswith('/'): return
    full_text = await get_full_text(message)
    if full_text is None:
        return
    urls = extract_urls(full_text)
    if not urls:
        await message.answer("❌ В этом режиме отправляйте только прямые ссылки для извлечения аудио.")
        return

    await message.answer(f"🔍 Найдено ссылок: {len(urls)}. Запускаю параллельное извлечение...")
    tasks = [process_single_audio(message, url, i, len(urls)) for i, url in enumerate(urls, start=1)]
    await asyncio.gather(*tasks)


async def main():
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
