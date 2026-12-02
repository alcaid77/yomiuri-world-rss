
import re
import time
import html
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

BASE_URL = "https://www.yomiuri.co.jp"
CATEGORY_URL = "https://www.yomiuri.co.jp/world/"
OUTPUT = "feed.xml"
MAX_ITEMS = 50

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
    )
}


def clean(text):
    return re.sub(r"\s+", " ", html.unescape(text or "")).strip()


def get_meta(soup, *names):
    for name in names:
        tag = soup.find("meta", attrs={"property": name})
        if not tag:
            tag = soup.find("meta", attrs={"name": name})
        if tag and tag.get("content"):
            value = clean(tag["content"])
            if value:
                return value
    return ""


def get_article_links(soup):
    results = []
    seen = set()

    for a in soup.find_all("a", href=True):
        href = urljoin(BASE_URL, a["href"])
        parsed = urlparse(href)

        if parsed.netloc not in ("www.yomiuri.co.jp", "yomiuri.co.jp"):
            continue

        path = parsed.path
        if not path.startswith("/world/"):
            continue

        if path.rstrip("/") == "/world":
            continue

        title = clean(a.get_text(" ", strip=True))

        if not title:
            img = a.find("img")
            title = clean(img.get("alt", "")) if img else ""

        if len(title) < 8 or href in seen:
            continue

        seen.add(href)
        results.append({"url": href, "title": title})

    return results[:MAX_ITEMS]


def summarize_paragraphs(paragraphs):
    paragraphs = [
        clean(p) for p in paragraphs
        if len(clean(p)) >= 35
    ]

    selected = []
    total = 0

    for p in paragraphs:
        if p in selected:
            continue
        selected.append(p)
        total += len(p)
        if total >= 450:
            break

    if not selected:
        return ""

    result = " ".join(selected)
    if len(result) > 450:
        result = result[:450].rsplit(" ", 1)[0]

    return result


def get_article(page, item):
    try:
        page.goto(
            item["url"],
            wait_until="domcontentloaded",
            timeout=45000
        )
        page.wait_for_timeout(1200)

        soup = BeautifulSoup(page.content(), "html.parser")

        title_tag = soup.find("h1")
        title = clean(title_tag.get_text(" ", strip=True)) if title_tag else item["title"]

        description = get_meta(
            soup,
            "og:description",
            "description",
            "twitter:description"
        )

        if description and description == title:
            description = ""

        date = (
            get_meta(soup, "article:published_time")
            or get_meta(soup, "date")
        )

        if not date:
            time_tag = soup.find("time")
            if time_tag:
                date = time_tag.get("datetime", "")

        if not description:
            body = (
                soup.select_one("article")
                or soup.select_one("#article-body")
                or soup.select_one(".article-body")
                or soup.select_one("main")
            )

            if body:
                for tag in body.select(
                    "script,style,nav,header,footer,"
                    "aside,figure,.related,.advertisement"
                ):
                    tag.decompose()

                paragraphs = [
                    p.get_text(" ", strip=True)
                    for p in body.find_all("p")
                ]
                description = summarize_paragraphs(paragraphs)

        if not description:
            description = title

        return {
            "title": title,
            "url": item["url"],
            "description": description,
            "date": date
        }

    except Exception as e:
        print("文章读取失败:", item["url"], str(e))
        return None


def parse_date(value):
    if not value:
        return datetime.now(timezone.utc)

    try:
        value = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)


def build_rss(items):
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")

    ET.SubElement(channel, "title").text = "読売新聞 国際 RSS"
    ET.SubElement(channel, "link").text = CATEGORY_URL
    ET.SubElement(channel, "description").text = "読売新聞 国际新闻栏目"
    ET.SubElement(channel, "language").text = "ja-JP"
    ET.SubElement(channel, "lastBuildDate").text = (
        datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
    )

    for data in items:
        node = ET.SubElement(channel, "item")
        ET.SubElement(node, "title").text = data["title"]
        ET.SubElement(node, "link").text = data["url"]
        ET.SubElement(node, "guid", isPermaLink="true").text = data["url"]
        ET.SubElement(node, "description").text = data["description"]
        ET.SubElement(node, "pubDate").text = (
            parse_date(data["date"]).strftime(
                "%a, %d %b %Y %H:%M:%S GMT"
            )
        )

    ET.indent(root, space="  ")

    ET.ElementTree(root).write(
        OUTPUT,
        encoding="utf-8",
        xml_declaration=True
    )


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(
            user_agent=HEADERS["User-Agent"],
            locale="ja-JP"
        )

        print("正在读取读卖新闻国际栏目...")
        page.goto(
            CATEGORY_URL,
            wait_until="domcontentloaded",
            timeout=60000
        )
        page.wait_for_timeout(4000)

        soup = BeautifulSoup(page.content(), "html.parser")
        articles = get_article_links(soup)

        print("栏目中找到", len(articles), "篇新闻")

        if not articles:
            raise RuntimeError("没有识别到国际栏目新闻，停止生成 RSS")

        results = []
        for index, article in enumerate(articles, 1):
            print(f"正在处理 {index}/{len(articles)}：{article['title']}")
            data = get_article(page, article)
            if data:
                results.append(data)
            time.sleep(0.5)

        browser.close()

    if not results:
        raise RuntimeError("没有成功读取任何新闻，停止生成 RSS")

    build_rss(results)
    print("=" * 50)
    print("RSS 生成成功")
    print("有效新闻数量：", len(results))
    print("输出文件：", OUTPUT)


if __name__ == "__main__":
    main()
