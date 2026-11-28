import re
import html as html_lib
import unicodedata
import xml.etree.ElementTree as ET
from io import BytesIO

import httpx
from markitdown import MarkItDown, StreamInfo
from config.logger import setup_logging
from plugins_func.register import register_function, ToolType, ActionResponse, Action
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.connection import ConnectionHandler


TAG = __name__
logger = setup_logging()

# Nguon tin Viet Nam qua RSS (ban goc chi co nguon Trung Quoc nen hay
# fallback ve The Paper — ban nay thay bang bao Viet Nam that).
VN_SOURCES = {
    "vnexpress": ("VnExpress", "https://vnexpress.net/rss/tin-moi-nhat.rss"),
    "dantri": ("Dân Trí", "https://dantri.com.vn/rss/tin-moi-nhat.rss"),
    "tuoitre": ("Tuổi Trẻ", "https://tuoitre.vn/home.rss"),
}
DEFAULT_SOURCE = "vnexpress"
MAX_ITEMS = 5


def _norm(name: str) -> str:
    s = unicodedata.normalize("NFD", str(name or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    s = s.replace("đ", "d").replace("Đ", "D").lower()
    return re.sub(r"[^a-z0-9]", "", s)


def _resolve_source(source) -> str:
    n = _norm(source)
    if "dantri" in n:
        return "dantri"
    if "tuoitre" in n:
        return "tuoitre"
    if "vnexpress" in n or "vne" in n:
        return "vnexpress"
    return DEFAULT_SOURCE


def _clean_text(raw: str, limit: int = 220) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    txt = html_lib.unescape(txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if len(txt) > limit:
        txt = txt[:limit].rsplit(" ", 1)[0] + "..."
    return txt


async def fetch_rss_items(url: str):
    """Lay danh sach tin tu RSS: [{title, link, desc}]."""
    headers = {"User-Agent": "Mozilla/5.0"}
    async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=3.0)) as client:
        response = await client.get(url, headers=headers, follow_redirects=True)
    if response.status_code != 200:
        logger.bind(tag=TAG).error(f"RSS HTTP {response.status_code}: {url}")
        return []
    root = ET.fromstring(response.content)
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        desc = _clean_text(it.findtext("description") or "")
        if title:
            items.append({"title": title, "link": link, "desc": desc})
    return items


async def fetch_news_detail(url):
    """Lay noi dung bai bao va lam sach bang MarkItDown (giu tu ban goc)."""
    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=3.0)) as client:
            response = await client.get(url, headers=headers, follow_redirects=True)
        md = MarkItDown(enable_plugins=False)
        result = md.convert_stream(
            BytesIO(response.content),
            stream_info=StreamInfo(
                mimetype="text/html",
                extension=".html",
                charset=response.encoding or "utf-8",
            ),
        )
        clean_text = result.text_content
        if not clean_text or len(clean_text.strip()) == 0:
            logger.bind(tag=TAG).warning(f"Noi dung bai bao rong: {url}")
            return ""
        return clean_text
    except Exception as e:
        logger.bind(tag=TAG).error(f"Lay chi tiet bai bao that bai: {e}")
        return ""


GET_NEWS_FROM_NEWSNOW_FUNCTION_DESC = {
    "type": "function",
    "function": {
        "name": "get_news_from_newsnow",
        "description": "Khi người dùng yêu cầu xem hoặc nghe tin tức Việt Nam thì gọi (ví dụ 'đọc tin tức', 'hôm nay có tin gì'). Nguồn tin: VnExpress (mặc định), Dân Trí, Tuổi Trẻ.",
        "parameters": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Tên báo Việt Nam: VnExpress, Dân Trí hoặc Tuổi Trẻ. Không bắt buộc — bỏ trống thì dùng VnExpress.",
                },
                "detail": {
                    "type": "boolean",
                    "description": "true khi người dùng muốn nghe chi tiết tin đầu tiên vừa đọc, mặc định false.",
                },
                "lang": {
                    "type": "string",
                    "description": "Mã ngôn ngữ của người dùng, ví dụ vi_VN.",
                },
            },
            "required": ["lang"],
        },
    },
}


@register_function(
    "get_news_from_newsnow",
    GET_NEWS_FROM_NEWSNOW_FUNCTION_DESC,
    ToolType.SYSTEM_CTL,
)
async def get_news_from_newsnow(
    conn: "ConnectionHandler",
    source: str = "VnExpress",
    detail: bool = False,
    lang: str = "vi_VN",
):
    """Doc tin tuc Viet Nam tu RSS cua VnExpress / Dan Tri / Tuoi Tre."""
    try:
        detail = str(detail).lower() == "true"
        if detail:
            last = getattr(conn, "last_newsnow_link", None) or {}
            url = last.get("url")
            title = last.get("title", "")
            if not url or url == "#":
                return ActionResponse(
                    Action.REQLLM,
                    "Chưa có tin nào vừa đọc để lấy chi tiết. Hãy bảo người dùng yêu cầu đọc tin tức trước.",
                    None,
                )
            logger.bind(tag=TAG).info(f"Lay chi tiet tin: {title} | {url}")
            content = await fetch_news_detail(url)
            if not content:
                return ActionResponse(
                    Action.REQLLM,
                    f"Không lấy được nội dung chi tiết của tin «{title}», hãy báo lại ngắn gọn cho người dùng.",
                    None,
                )
            report = (
                f"Dưới đây là nội dung bài báo «{title}». Hãy tóm tắt và đọc cho người dùng bằng tiếng Việt, "
                f"tự nhiên, đủ các ý chính, không thêm thông tin ngoài bài báo:\n\n{content[:6000]}"
            )
            return ActionResponse(Action.REQLLM, report, None)

        key = _resolve_source(source)
        name, feed_url = VN_SOURCES[key]
        logger.bind(tag=TAG).info(f"Doc tin: nguon={name} | feed={feed_url}")
        items = await fetch_rss_items(feed_url)
        if not items:
            return ActionResponse(
                Action.REQLLM,
                f"Không lấy được tin từ {name} lúc này, hãy báo lại ngắn gọn và gợi ý thử lại sau hoặc đổi nguồn tin khác.",
                None,
            )

        top = items[:MAX_ITEMS]
        if not hasattr(conn, "last_newsnow_link"):
            conn.last_newsnow_link = {}
        conn.last_newsnow_link = {
            "url": top[0]["link"],
            "title": top[0]["title"],
            "source_id": key,
        }

        lines = [
            f"Dưới đây là {len(top)} tin mới nhất từ {name}. Hãy đọc cho người dùng bằng tiếng Việt, "
            "tự nhiên như đọc báo: mỗi tin đọc tiêu đề kèm ý chính trong phần tóm tắt, đọc đủ thông tin, "
            "không thêm dữ kiện ngoài dữ liệu. Đọc xong thì nhắc nhẹ rằng muốn nghe chi tiết tin đầu tiên "
            "thì cứ nói 'đọc chi tiết'.",
            "",
        ]
        for i, it in enumerate(top, 1):
            line = f"{i}. {it['title']}"
            if it["desc"]:
                line += f" — {it['desc']}"
            lines.append(line)
        return ActionResponse(Action.REQLLM, "\n".join(lines), None)

    except Exception as e:
        logger.bind(tag=TAG).error(f"Lay tin tuc loi: {e}")
        return ActionResponse(
            Action.REQLLM,
            "Có lỗi khi lấy tin tức, hãy báo lại ngắn gọn cho người dùng và gợi ý thử lại sau.",
            None,
        )
