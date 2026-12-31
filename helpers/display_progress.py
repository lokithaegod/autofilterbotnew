#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# (c) Shrimadhav U K | gautamajay52

import logging
import math
import os
import time

from pyrogram.errors import RPCError
from pyrogram.errors.exceptions import FloodWait
from __init__ import (
    FINISHED_PROGRESS_STR,
    UN_FINISHED_PROGRESS_STR,
    gDict,
    LOGGER,
)
from pyrogram import Client
from helpers.telegram_flood import cooldown_remaining, remember_flood_wait

logging.basicConfig(
    level=logging.DEBUG, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message


next_chat_edit = {}
editing_chats = set()


async def edit_mux_progress(message, text, *, caption=False, final=False, **kwargs):
    chat_id = message.chat.id
    if chat_id in editing_chats or (not final and time.monotonic() < next_chat_edit.get(chat_id, 0)):
        return
    editing_chats.add(chat_id)
    key = f"edit:{chat_id}"
    try:
        if await cooldown_remaining(key):
            return
        next_chat_edit[chat_id] = time.monotonic() + 15
        if caption:
            await message.edit_caption(caption=text, **kwargs)
        else:
            await message.edit(text, **kwargs)
    except FloodWait as exc:
        await remember_flood_wait(key, exc)
    except (RPCError, OSError):
        logger.debug("Could not edit mux progress.", exc_info=True)
    finally:
        editing_chats.discard(chat_id)


class Progress:
    def __init__(self, from_user, client, mess: Message):
        self._from_user = from_user
        self._client = client
        self._mess = mess
        self._cancelled = False
        self._next_edit = 0.0

    @property
    def is_cancelled(self):
        chat_id = self._mess.chat.id
        mes_id = self._mess.id
        if mes_id in gDict.get(chat_id, ()):
            self._cancelled = True
        return self._cancelled

    async def progress_for_pyrogram(self, current, total, ud_type, start, count=""):
        chat_id = self._mess.chat.id
        mes_id = self._mess.id
        from_user = self._from_user
        now = time.time()
        diff = max(now - start, 0.001)
        if self.is_cancelled:
            LOGGER.info("stopping ")
            await self._client.stop_transmission()
            return

        tick = time.monotonic()
        if total > 0 and current > 0 and tick >= self._next_edit:
            self._next_edit = tick + 15
            percentage = min(100, current * 100 / total)
            speed = current / diff
            elapsed_time = round(diff) * 1000
            time_to_completion = round((total - current) / speed) * 1000
            estimated_total_time = time_to_completion

            elapsed_time = TimeFormatter(milliseconds=elapsed_time)
            estimated_total_time = TimeFormatter(milliseconds=estimated_total_time)

            progress = "\n<code>[{0}{1}] {2}%</code>\n".format(
                "".join(
                    [FINISHED_PROGRESS_STR for i in range(math.floor(percentage / 5))]
                ),
                "".join(
                    [
                        UN_FINISHED_PROGRESS_STR
                        for i in range(20 - math.floor(percentage / 5))
                    ]
                ),
                round(percentage, 2),
            )
            # cpu = "{psutil.cpu_percent()}%"
            tmp = (
                progress
                + "\n**⌧ Total 🗃:**` 〚{1}〛`\n**⌧ Done ✅ :**` 〚{0}〛`\n**⌧ Speed 📊 :** ` 〚{2}/s〛`\n**⌧ ETA 🔃 :**` 〚{3}〛`\n {4}".format(
                    humanbytes(current),
                    humanbytes(total),
                    humanbytes(speed),
                    # elapsed_time if elapsed_time != '' else "0 s",
                    estimated_total_time if estimated_total_time != "" else "0 s",
                    count
                )
            )
            text = f"{ud_type}\n {tmp}"
            if self._mess.photo:
                await edit_mux_progress(self._mess, text, caption=True)
            else:
                reply_markup = InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                "⛔ Cancel ⛔",
                                callback_data=(
                                    f"gUPcancel/{chat_id}/{mes_id}/{from_user}"
                                ).encode("UTF-8"),
                            )
                        ]
                    ]
                )
                await edit_mux_progress(self._mess, text, reply_markup=reply_markup)


def stage_progress(message, label, *, unit="time", transfer_details=False, edit_interval=15):
    next_edit = 0.0
    last_text = None
    last_update = time.monotonic()
    last_current = 0

    async def update(current, total):
        nonlocal next_edit, last_text, last_update, last_current
        now = time.monotonic()
        if now < next_edit and not (total and current >= total):
            return
        if total and math.isfinite(total) and total > 0:
            percent = min(100, max(0, int(100 * current / total)))
            filled = percent // 10
            status = f"{'█' * filled}{'░' * (10 - filled)} {percent}%"
        else:
            status = f"{current:.0f} s processed"
        if unit == "bytes" and total:
            status += f"\n{current / 1_000_000:.1f} / {total / 1_000_000:.1f} MB"
            if transfer_details:
                speed = (current - last_current) / max(now - last_update, 0.001)
                if speed > 0:
                    remaining = max(0, math.ceil((total - current) / speed))
                    status += f" · {speed / 1_000_000:.2f} MB/s · ETA {remaining // 60}m {remaining % 60:02d}s"
                last_update, last_current = now, current
        text = f"{label}\n{status}"
        if text == last_text:
            return
        next_edit = now + edit_interval
        last_text = text
        try:
            if getattr(message, "chat", None) is not None:
                await edit_mux_progress(message, text, parse_mode=None)
            else:
                await message.edit(text, parse_mode=None)
        except FloodWait as exc:
            next_edit = now + max(edit_interval, exc.value)
        except (RPCError, OSError):
            pass

    return update


def humanbytes(size):
    # https://stackoverflow.com/a/49361727/4723940
    # 2**10 = 1024
    if not size:
        return ""
    power = 2**10
    n = 0
    Dic_powerN = {0: "", 1: "K", 2: "M", 3: "G", 4: "T"}
    while size > power:
        size /= power
        n += 1
    return f"{str(round(size, 2))} {Dic_powerN[n]}B"


def TimeFormatter(milliseconds: int) -> str:
    seconds, milliseconds = divmod(int(milliseconds), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    tmp = (
        ((str(days) + "d, ") if days else "")
        + ((str(hours) + "h, ") if hours else "")
        + ((str(minutes) + "m, ") if minutes else "")
        + ((str(seconds) + "s, ") if seconds else "")
        + ((str(milliseconds) + "ms, ") if milliseconds else "")
    )
    return tmp[:-2]
