# -*- coding: utf-8 -*-
"""
Plugin glue: play_music_online

Goi MCP server nhac rieng (music-mcp, streamable-http) de tim + tai bai hat
tu YouTube (qua resolver tren VPS mail) hoac SoundCloud, roi day audio ra
mach bang dung co che cua play_music
(TTSMessageDTO ContentType.FILE qua conn.tts.tts_text_queue).

Ly do can glue: ServerMCPExecutor cua xiaozhi chi tra text ve LLM
(Action.REQLLM), khong co duong day audio xuong thiet bi.
"""
import json
import os
import traceback
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from core.providers.tts.dto.dto import TTSMessageDTO, SentenceType, ContentType
from plugins_func.register import register_function, ToolType, ActionResponse, Action

if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__

MCP_URL = os.environ.get("MUSIC_MCP_URL", "http://music-mcp:8765/mcp")

play_music_online_function_desc = {
    "type": "function",
    "function": {
        "name": "play_music_online",
        "description": (
            "Tìm và phát một bài hát CỤ THỂ từ kho nhạc trực tuyến (YouTube và "
            "SoundCloud) theo tên bài hát và/hoặc tên ca sĩ. LUÔN dùng hàm này "
            "khi người dùng nêu tên bài hát hoặc ca sĩ cụ thể, vì kho trực "
            "tuyến có rất nhiều bài, không bị giới hạn như thư viện có sẵn "
            "trong máy."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "song_query": {
                    "type": "string",
                    "description": "Tên bài hát kèm tên ca sĩ nếu người dùng có nêu, giữ nguyên tiếng Việt. Ví dụ: 'Chạy Ngay Đi Sơn Tùng M-TP', 'Đi Về Nhà Đen Vâu'.",
                }
            },
            "required": ["song_query"],
        },
    },
}


async def _resolve_via_mcp(query: str) -> dict:
    http_client = httpx2.AsyncClient(
        headers={}, timeout=httpx2.Timeout(120, connect=10, read=115)
    )
    async with AsyncExitStack() as stack:
        stack.push_async_callback(http_client.aclose)
        r, w = await stack.enter_async_context(
            streamable_http_client(
                url=MCP_URL, http_client=http_client, terminate_on_close=True
            )
        )
        session = await stack.enter_async_context(ClientSession(r, w))
        await session.initialize()
        res = await session.call_tool("resolve_music", arguments={"query": query})
        text = res.content[0].text if res.content else "{}"
        return json.loads(text)


@register_function("play_music_online", play_music_online_function_desc, ToolType.SYSTEM_CTL)
async def play_music_online(conn: "ConnectionHandler", song_query: str):
    try:
        data = await _resolve_via_mcp(song_query)
    except Exception as e:
        conn.logger.bind(tag=TAG).error(f"Loi goi music-mcp: {e}")
        conn.logger.bind(tag=TAG).error(traceback.format_exc())
        return ActionResponse(
            action=Action.RESPONSE,
            result=str(e),
            response="Dạ, kho nhạc trực tuyến đang bị lỗi, em chưa mở được bài này anh ơi",
        )

    if not data.get("found"):
        conn.logger.bind(tag=TAG).info(
            f"Khong tim thay bai: {song_query} ({data.get('reason')})"
        )
        return ActionResponse(
            action=Action.RESPONSE,
            result="Không tìm thấy bài hát trong kho nhạc trực tuyến",
            response=f"Dạ, em tìm không thấy bài {song_query} trong kho nhạc trực tuyến rồi anh ơi, anh thử tên khác xem sao nhé",
        )

    title = (data.get("title") or song_query).strip()
    music_path = data.get("file") or ""
    if not music_path or not os.path.exists(music_path):
        conn.logger.bind(tag=TAG).error(f"File nhac khong ton tai: {music_path}")
        return ActionResponse(
            action=Action.RESPONSE,
            result="File nhạc không tồn tại sau khi tải",
            response="Dạ, em tải bài này về mà bị lỗi file rồi anh ơi",
        )

    # Day audio ra mach: trung nguyen mau cua play_local_music (play_music.py)
    text = f"Dạ, em mở bài {title} cho anh nghe"
    conn.tts.store_tts_text(conn.sentence_id, text)
    if conn.intent_type == "intent_llm":
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=conn.sentence_id,
                sentence_type=SentenceType.FIRST,
                content_type=ContentType.ACTION,
            )
        )
    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=conn.sentence_id,
            sentence_type=SentenceType.MIDDLE,
            content_type=ContentType.TEXT,
            content_detail=text,
        )
    )
    conn.tts.tts_text_queue.put(
        TTSMessageDTO(
            sentence_id=conn.sentence_id,
            sentence_type=SentenceType.MIDDLE,
            content_type=ContentType.FILE,
            content_file=music_path,
        )
    )
    if conn.intent_type == "intent_llm":
        conn.tts.tts_text_queue.put(
            TTSMessageDTO(
                sentence_id=conn.sentence_id,
                sentence_type=SentenceType.LAST,
                content_type=ContentType.ACTION,
            )
        )
    conn.logger.bind(tag=TAG).info(
        f"Dang phat tu kho truc tuyen: {title} -> {music_path} (cached={data.get('cached')})"
    )
    return ActionResponse(
        action=Action.RECORD,
        result=f"Đã phát bài {title} từ kho nhạc trực tuyến",
        response=text,
    )
