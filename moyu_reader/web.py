"""Web novel fetching, decoding, parsing, and next-page discovery."""

import copy
import hashlib
import html
import io
import os
import re
import tempfile
import unicodedata
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import chardet
import requests
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

try:
    from PIL import ImageFont
    _PIL_OK = True
except Exception:
    ImageFont = None
    _PIL_OK = False


class WebFetcher:
    """抓取网页小说内容"""

    _DROP_TAGS = {
        "script", "style", "noscript", "iframe", "svg", "canvas",
        "button", "input", "select", "textarea", "form", "nav",
        "header", "footer", "aside",
    }
    _BLOCK_TAGS = {
        "p", "div", "section", "article", "main", "li", "ul", "ol",
        "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6",
        "table", "tr", "td", "th",
    }
    _JUNK_MARKER_RE = re.compile(
        r"(?:^|[\s_-])(?:ad|ads|advert|advertisement|banner|breadcrumb|"
        r"comment|footer|header|menu|nav|navigation|recommend|related|"
        r"share|sidebar|toolbar|popup)(?:$|[\s_-])",
        re.IGNORECASE,
    )
    _NAV_LINE_RE = re.compile(
        r"^(?:上一[章节页篇]|下一[章节页篇]|返回(?:目录|书页|首页)|"
        r"章节目录|加入书签|投推荐票|手机阅读|请收藏本站|"
        r"本站(?:域名|网址)|最新章节)[：:\s>»]*$"
    )
    _NAV_TOKEN_RE = re.compile(
        r"上一[章节页篇]|下一[章节页篇]|返回(?:目录|书页|首页)|"
        r"章节目录|目录|加入书签|投推荐票|手机阅读|请收藏本站"
    )
    _NEXT_LABEL_RE = re.compile(
        r"(?:下一(?:章|页|頁|节|節|回|篇)|下页|下頁|后一章|後一章|"
        r"次(?:章|页|頁)|next\s*(?:chapter|page|ch)?|続き)",
        re.IGNORECASE,
    )
    _NEXT_MARKER_RE = re.compile(
        r"(?:chapter[-_]?next|next[-_]?chapter|next[-_]?page|"
        r"nextpage|reader[-_]?next|下一[章节页頁节節回篇])",
        re.IGNORECASE,
    )
    _PREV_LABEL_RE = re.compile(
        r"(?:上一(?:章|页|頁|节|節|回|篇)|上页|上頁|前一章)",
        re.IGNORECASE,
    )
    _INVISIBLE_RE = re.compile(
        r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f"
        r"\u200b-\u200f\u202a-\u202e\u2060\ufeff"
        r"\ufffd\u25a0\u25a1\u2610]"
    )

    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        )
    }

    @staticmethod
    def fetch(url: str) -> dict:
        resp = requests.get(url, headers=WebFetcher.HEADERS, timeout=15)
        soup = BeautifulSoup(WebFetcher._decode_response(resp), "lxml")

        title = WebFetcher._extract_title(soup)
        next_url = WebFetcher._find_next_link(soup, url)
        content = WebFetcher._extract_content(soup)
        font_path = None
        text_font_paths = []
        if re.search(r"[\ue000-\uf8ff]", content):
            font_path = WebFetcher._fetch_custom_font(soup, url)
            if font_path:
                text_font_paths = WebFetcher._fetch_companion_fonts(
                    f"{title}\n{content}"
                )
        if next_url:
            next_url = urljoin(url, next_url)

        return {
            "title": title,
            "content": content,
            "next_url": next_url,
            "font_path": font_path,
            "text_font_paths": text_font_paths,
        }

    @staticmethod
    def _font_urls(soup: BeautifulSoup) -> list[str]:
        """提取页面 @font-face 中的字体地址，优先 TrueType/OpenType。"""
        urls = []
        for style in soup.find_all("style"):
            css = style.get_text()
            for face in re.findall(r"@font-face\s*\{(.*?)\}", css, re.DOTALL | re.IGNORECASE):
                for _quote, url in re.findall(
                        r"url\(\s*(['\"]?)(.*?)\1\s*\)", face, re.IGNORECASE):
                    if re.search(r"\.(?:otf|ttf|woff2?)(?:\?|$)", url, re.IGNORECASE):
                        urls.append(url)
        order = {".otf": 0, ".ttf": 1, ".woff": 2, ".woff2": 3}
        return sorted(
            dict.fromkeys(urls),
            key=lambda url: order.get(os.path.splitext(url.split("?", 1)[0])[1].lower(), 9),
        )

    @staticmethod
    def _fetch_custom_font(soup: BeautifulSoup, page_url: str) -> str | None:
        """下载网页动态字体并缓存到临时目录，用于还原私有区字符。"""
        for font_url in WebFetcher._font_urls(soup):
            try:
                absolute = urljoin(page_url, font_url)
                headers = dict(WebFetcher.HEADERS)
                headers["Referer"] = page_url
                resp = requests.get(absolute, headers=headers, timeout=15)
                data = resp.content
                if resp.status_code != 200 or not (1000 <= len(data) <= 20 * 1024 * 1024):
                    continue
                if _PIL_OK:
                    ImageFont.truetype(io.BytesIO(data), 16)
                suffix = os.path.splitext(absolute.split("?", 1)[0])[1].lower() or ".font"
                digest = hashlib.sha1(data).hexdigest()[:20]
                path = os.path.join(
                    tempfile.gettempdir(), f"moyu-web-font-{digest}{suffix}"
                )
                if not os.path.exists(path):
                    with open(path, "wb") as f:
                        f.write(data)
                return path
            except Exception:
                continue
        return None

    @staticmethod
    def _fetch_companion_fonts(text: str) -> list[str]:
        """为动态字体页面获取同设计的正文子集字体，避免两套字形混排。"""
        chars = "".join(dict.fromkeys(
            char for char in text
            if (not 0xE000 <= ord(char) <= 0xF8FF)
            and not char.isspace()
            and unicodedata.category(char)[0] != "C"
        ))
        if not chars:
            return []

        chunks = []
        chunk = []
        size = 0
        for char in chars:
            encoded_size = len(quote(char, safe=""))
            if chunk and size + encoded_size > 5500:
                chunks.append("".join(chunk))
                chunk, size = [], 0
            chunk.append(char)
            size += encoded_size
        if chunk:
            chunks.append("".join(chunk))

        paths = []
        for chunk in chunks:
            digest = hashlib.sha1(("noto-sc:" + chunk).encode("utf-8")).hexdigest()[:20]
            path = os.path.join(
                tempfile.gettempdir(), f"moyu-web-text-{digest}.ttf"
            )
            if os.path.exists(path):
                paths.append(path)
                continue
            try:
                css_url = (
                    "https://fonts.googleapis.com/css2?"
                    "family=Noto+Sans+SC:wght@400&text=" + quote(chunk, safe="")
                )
                css = requests.get(
                    css_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15
                )
                match = re.search(r"url\((https://[^)]+)\)", css.text)
                if css.status_code != 200 or not match:
                    continue
                font = requests.get(
                    match.group(1), headers={"User-Agent": "Mozilla/5.0"}, timeout=15
                )
                data = font.content
                if font.status_code != 200 or len(data) > 5 * 1024 * 1024:
                    continue
                if _PIL_OK:
                    ImageFont.truetype(io.BytesIO(data), 16)
                with open(path, "wb") as f:
                    f.write(data)
                paths.append(path)
            except Exception:
                continue
        return paths

    @staticmethod
    def _decode_response(resp) -> str:
        """按候选编码逐项解码，避免 requests 把 GBK 网页误判成西文编码。"""
        raw = resp.content
        candidates = []
        content_type = resp.headers.get("content-type", "")
        match = re.search(r"charset=([\w-]+)", content_type, re.IGNORECASE)
        if match and match.group(1).lower() not in ("iso-8859-1", "latin-1"):
            candidates.append(match.group(1))
        candidates.append("utf-8")
        if resp.apparent_encoding:
            candidates.append(resp.apparent_encoding)
        detected = chardet.detect(raw).get("encoding")
        if detected:
            candidates.append(detected)
        candidates.append("gb18030")

        best_text = ""
        best_score = None
        seen = set()
        for encoding in candidates:
            key = encoding.lower()
            if key in seen:
                continue
            seen.add(key)
            try:
                text = raw.decode(encoding, errors="replace")
            except (LookupError, UnicodeError):
                continue
            score = (
                text.count("\ufffd") * 200
                + len(WebFetcher._INVISIBLE_RE.findall(text)) * 10
                + len(re.findall(r"(?:Ã.|Â.|â€|ï¿½)", text)) * 5
                + len(re.findall(r"[\u0080-\u00ff]", text)) * 2
            )
            if best_score is None or score < best_score:
                best_text, best_score = text, score
        return best_text or raw.decode("utf-8", errors="replace")

    @staticmethod
    def _extract_title(soup: BeautifulSoup) -> str:
        for tag in ("h1", "h2", "h3"):
            el = soup.find(tag)
            if el:
                title = WebFetcher._clean_fragment(el.get_text(" ", strip=True))
                if title:
                    return title
        t = soup.find("title")
        title = WebFetcher._clean_fragment(t.get_text(" ", strip=True)) if t else ""
        return title or "未知标题"

    @classmethod
    def _extract_content(cls, soup: BeautifulSoup) -> str:
        ids = [
            "content", "chaptercontent", "booktxt", "book_text",
            "htmlContent", "chapter-content", "articlecontent",
            "TextContent", "text_content", "nr1",
        ]
        classes = [
            "content", "chapter_content", "book_text", "readcontent",
            "read-content", "article-content", "novelcontent",
            "txtnav", "contentbox", "RBGBookDetailcontent",
        ]

        elements = []
        seen = set()

        def add(el):
            if el is not None and id(el) not in seen:
                seen.add(id(el))
                elements.append(el)

        for cid in ids:
            add(soup.find(id=cid))

        for css_class in classes:
            for el in soup.find_all(class_=css_class):
                add(el)

        for el in soup.find_all(["article", "main"]):
            add(el)
        for el in soup.find_all("div"):
            marker = " ".join((
                el.get("id", ""),
                " ".join(el.get("class", [])),
            ))
            if re.search(r"(?:chapter|article|read|content|text)", marker, re.IGNORECASE):
                add(el)

        best, best_score = "", float("-inf")
        for el in elements:
            text = cls._text_from_element(el)
            if not text:
                continue
            link_text = "".join(a.get_text(" ", strip=True) for a in el.find_all("a"))
            score = len(text) + text.count("\n") * 25 - len(link_text) * 2
            if score > best_score:
                best, best_score = text, score

        if len(best) < 200:
            paragraphs = []
            for p in soup.find_all("p"):
                text = cls._text_from_element(p)
                if len(text) >= 10:
                    paragraphs.append(text)
            p_text = cls._clean_text("\n".join(paragraphs))
            if len(p_text) > len(best):
                best = p_text

        if len(best) < 100:
            body = soup.find("body")
            if body:
                best = cls._text_from_element(body)

        return best or "未能提取到正文内容，请检查 URL 是否正确。"

    @classmethod
    def _text_from_element(cls, element: Tag) -> str:
        """按块级标签分段、行内标签拼接，避免一句正文被拆成多行。"""
        work = copy.deepcopy(element)
        for tag in list(work.find_all(True)):
            if tag.decomposed:
                continue
            name = (tag.name or "").lower()
            marker = " ".join((
                str(tag.get("id", "")),
                " ".join(tag.get("class", [])),
            ))
            style = str(tag.get("style", "")).replace(" ", "").lower()
            hidden = (
                tag.has_attr("hidden")
                or tag.get("aria-hidden", "").lower() == "true"
                or "display:none" in style
                or "visibility:hidden" in style
            )
            if (name in cls._DROP_TAGS or hidden
                    or cls._JUNK_MARKER_RE.search(marker)):
                tag.decompose()

        chunks = []

        def walk(node):
            for child in node.children:
                if isinstance(child, Comment):
                    continue
                if isinstance(child, NavigableString):
                    chunks.append(str(child))
                    continue
                if not isinstance(child, Tag):
                    continue
                name = (child.name or "").lower()
                if name == "br":
                    chunks.append("\n")
                elif name in cls._BLOCK_TAGS:
                    chunks.append("\n")
                    walk(child)
                    chunks.append("\n")
                else:
                    walk(child)

        walk(work)
        return cls._clean_text("".join(chunks))

    @classmethod
    def _clean_fragment(cls, text: str) -> str:
        text = cls._INVISIBLE_RE.sub("", text or "")
        text = text.replace("\r", " ").replace("\n", " ")
        text = re.sub(r"[ \t\f\v\u00a0]+", " ", text)
        text = re.sub(
            r"(?<=[\u3400-\u9fff\ue000-\uf8ff]) +"
            r"(?=[\u3400-\u9fff\ue000-\uf8ff])",
            "",
            text,
        )
        text = re.sub(r" +([，。！？；：、”’）】》])", r"\1", text)
        text = re.sub(r"([“‘（【《]) +", r"\1", text)
        return text.strip()

    @classmethod
    def _clean_text(cls, text: str) -> str:
        text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
        text = cls._INVISIBLE_RE.sub("", text)
        paragraphs = []
        previous = None
        for raw in re.split(r"\n+", text):
            para = cls._clean_fragment(raw)
            if not para:
                continue
            if len(para) <= 40 and cls._NAV_LINE_RE.match(para):
                continue
            if (len(para) <= 60
                    and len(cls._NAV_TOKEN_RE.findall(para)) >= 2):
                continue
            if len(para) <= 120 and re.fullmatch(
                    r"(?:https?://|www\.)\S+", para, re.IGNORECASE):
                continue
            if para == previous:
                continue
            paragraphs.append(para)
            previous = para
        return "\n".join(paragraphs)

    @staticmethod
    def _valid_next_href(href: str | None) -> str | None:
        if not href:
            return None
        href = html.unescape(str(href).strip())
        lower = href.lower()
        if not href or href.startswith("#") or lower.startswith(("mailto:", "tel:")):
            return None
        match = re.search(
            r"""(?:location(?:\.href)?\s*=|window\.location(?:\.href)?\s*=|"""
            r"""location\.(?:replace|assign)\s*\(\s*|window\.open\s*\(\s*)"""
            r"""['"]([^'"]+)""",
            href,
            re.IGNORECASE,
        )
        if match:
            return match.group(1)
        if lower.startswith("javascript:"):
            return None
        return href

    @staticmethod
    def _next_from_url_pattern(page_url: str | None) -> str | None:
        """为没有显式链接的分页站推导下一页地址。"""
        if not page_url:
            return None
        parts = urlsplit(page_url)
        path = parts.path
        patterns = (
            (r"_(\d+)(/?)$", 1),
            (r"(/page/)(\d+)(/?)$", 2),
        )
        for pattern, number_group in patterns:
            match = re.search(pattern, path, re.IGNORECASE)
            if match:
                next_page = int(match.group(number_group)) + 1
                start, end = match.span(number_group)
                replaced = path[:start] + str(next_page) + path[end:]
                return urlunsplit((
                    parts.scheme, parts.netloc, replaced, parts.query, ""
                ))

        query_match = re.search(r"(^|&)(page|p|pn)=(\d+)(?=&|$)", parts.query, re.IGNORECASE)
        if query_match:
            next_page = int(query_match.group(3)) + 1
            query = (
                parts.query[:query_match.start(3)]
                + str(next_page)
                + parts.query[query_match.end(3):]
            )
            return urlunsplit((
                parts.scheme, parts.netloc, path, query, ""
            ))
        return None

    @classmethod
    def _find_next_link(cls, soup: BeautifulSoup, page_url: str | None = None) -> str | None:
        # 1. 标准 rel=next（独立站和阅读站最可靠的声明）。
        for element in soup.find_all(["a", "link"], href=True):
            rel = " ".join(element.get("rel", [])).lower()
            if "next" in rel.split():
                href = cls._valid_next_href(element.get("href"))
                if href:
                    return href

        # 2. 根据可见文字或无障碍标签识别，覆盖简繁体和常见“下一章”写法。
        for a in soup.find_all("a", href=True):
            labels = (
                a.get_text(" ", strip=True),
                a.get("aria-label", ""),
                a.get("title", ""),
            )
            if any(cls._NEXT_LABEL_RE.search(label or "") for label in labels):
                href = cls._valid_next_href(a.get("href"))
                if href:
                    return href

        # 3. class/id 明确包含 next chapter/page 的链接或按钮。
        for element in soup.find_all(["a", "button", "div", "span", "li"]):
            marker = " ".join((
                str(element.get("id", "")),
                " ".join(element.get("class", [])),
                str(element.get("aria-label", "")),
                str(element.get("title", "")),
            ))
            label = element.get_text(" ", strip=True)
            if not (cls._NEXT_MARKER_RE.search(marker)
                    or cls._NEXT_LABEL_RE.search(label)):
                continue
            href = cls._valid_next_href(
                element.get("href")
                or element.get("data-href")
                or element.get("data-url")
                or element.get("data-next")
                or element.get("data-next-href")
                or element.get("data-next-url")
                or element.get("onclick")
            )
            if href:
                return href

        # 3b. 只有箭头、但 id/class 恰为 next 的章节按钮。
        for a in soup.find_all("a", href=True):
            marker = " ".join((
                str(a.get("id", "")),
                " ".join(a.get("class", [])),
            )).lower()
            if not re.search(r"(?:^|[\s_-])next(?:$|[\s_-])", marker):
                continue
            href = cls._valid_next_href(a.get("href"))
            if not href:
                continue
            if re.search(r"(?:next|chapter|reader)", href, re.IGNORECASE):
                return href
            parent = a.parent
            for _depth in range(3):
                if not isinstance(parent, Tag):
                    break
                parent_marker = " ".join((
                    str(parent.get("id", "")),
                    " ".join(parent.get("class", [])),
                ))
                context = parent.get_text(" ", strip=True)
                if (len(context) <= 300
                        and (cls._PREV_LABEL_RE.search(context)
                             or re.search(
                                 r"(?:chapter|reader|pagination)",
                                 parent_marker,
                                 re.IGNORECASE))):
                    return href
                parent = parent.parent

        # 4. 明确的 next 数据属性，不扫描普通 data-url，避免误取轮播或广告。
        for element in soup.find_all(True):
            for attr in ("data-next-href", "data-next-url"):
                if element.has_attr(attr):
                    href = cls._valid_next_href(element.get(attr))
                    if href:
                        return href

        # 5. 页面状态中的下一章 ID/URL（番茄等阅读站使用按钮而不是链接）。
        scripts = " ".join(
            script.get_text(" ", strip=True)
            for script in soup.find_all("script")
            if any(word in script.get_text(" ", strip=True).lower()
                   for word in ("nextitemid", "nextchapter", "nextpage", "nexturl"))
        )
        id_match = re.search(
            r'"(?:nextItemId|nextChapterItemId|nextChapterId|nextPageId)"'
            r'\s*:\s*"?(\d+)"?',
            scripts,
        )
        if id_match and page_url:
            next_id = id_match.group(1)
            if "/reader/" in page_url:
                base_url = page_url.split("?", 1)[0].split("#", 1)[0]
                return re.sub(
                    r"(/reader/)[^/?#]+",
                    rf"\g<1>{next_id}",
                    base_url,
                    count=1,
                )
            return urljoin(page_url, f"/reader/{next_id}")
        url_match = re.search(
            r'"(?:nextUrl|nextHref|nextChapterUrl|nextChapterHref|'
            r'nextPageUrl|nextPageHref)"\s*:\s*"([^"]+)"',
            scripts,
            re.IGNORECASE,
        )
        if url_match:
            value = unquote(url_match.group(1).replace("\\/", "/"))
            return cls._valid_next_href(value)

        # 兼容不同站点自定义的 next* 状态字段。
        for key, value in re.findall(
                r'"([^"]{0,80}next[^"]{0,80})"\s*:\s*"([^"]+)"',
                scripts,
                re.IGNORECASE):
            key_lower = key.lower()
            if not re.search(r"next(?:chapter|page|item|url|href)", key_lower):
                continue
            if re.search(r"title|name|text|status|count|enable|has|exist", key_lower):
                continue
            if (not key_lower.endswith(("id", "url", "href", "link", "path"))
                    and key_lower not in {
                        "next", "nextchapter", "nextpage", "nextitem",
                    }):
                continue
            value = unquote(
                value.replace("\\u002F", "/").replace("\\/", "/")
            )
            href = cls._valid_next_href(value)
            if href and href.lower() not in ("null", "none", "false"):
                return href
        return cls._next_from_url_pattern(page_url)

