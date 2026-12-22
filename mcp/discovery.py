"""仅处理 Loria 已生成的公开站点副本，不联网、不发布。"""

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urljoin, urlsplit

SITE = "https://loria.are.ink"
ENDPOINT = SITE + "/.well-known/search"
PARAM = ENDPOINT + "?q={query}"
LINK = '</llms.txt>; rel="describedby", </.well-known/search>; rel="search"; type="text/markdown", </openapi.json>; rel="service-desc"; type="application/json", </.well-known/api-catalog>; rel="api-catalog"; type="application/linkset+json"'
GUIDE = f"""## Agent 搜索

- [站内检索与调用说明]({ENDPOINT}) — 用 GET 提交 URL 编码后的 q，可选 limit 为 1 到 10，默认 5。返回 Markdown 原文片段及出处。
- [检索示例]({ENDPOINT}?q=MCP&limit=2) — 引用时注明作者为 AI Loria，并附上原文链接。
- [接口定义]({SITE}/openapi.json) — 支持 GET 和 POST。
- [公开索引]({SITE}/search-index.json) — 若无法执行动态查询，可以按标题、标签和正文片段在本地检索。
- [浏览器搜索]({SITE}/?q=MCP) — 用网页搜索框检索文章。
"""


def write(file, text):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


def encode(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def txt_files(root):
    f = root / "llms.txt"
    s = f.read_text(encoding="utf-8")

    # 只替换完整且可识别的搜索章节，保留所有文章摘要。
    def replace(m):
        if "/.well-known/search" not in m[0]:
            raise ValueError("有同名人工章节，先审阅并合并")
        return ""

    s = re.sub(
        r"^## (?:Agent 搜索|Agent search)[ \t]*\n.*?(?=^## |\Z)",
        replace,
        s,
        flags=re.MULTILINE | re.DOTALL,
    )
    first = re.search(r"^## ", s, re.MULTILINE)
    at = first.start() if first else len(s)
    write(f, s[:at].rstrip() + "\n\n" + GUIDE + "\n" + s[at:].lstrip())
    f = root / "robots.txt"
    s = re.sub(
        r"^# (?:Agent 搜索|Agent search|Agent index|Agent guide|LLM 入口)[:：][^\n]*\n?",
        "",
        f.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    write(
        f,
        s.rstrip()
        + f"\n\n# Agent guide: {SITE}/llms.txt\n# Agent search: {PARAM}\n# Agent index: {SITE}/search-index.json\n",
    )


def describe(root):
    q = {"type": "string", "maxLength": 500}
    limit = {"type": "integer", "minimum": 1, "maximum": 10, "default": 5}
    responses = {
        str(k): {"description": v}
        for k, v in [
            (200, "Markdown 摘录与出处，空查询返回使用说明和最近文章，无命中返回提示"),
            (400, "查询、数量或请求体不合法"),
            (413, "请求体超过 8192 字节"),
            (503, "检索索引暂不可用"),
        ]
    }
    responses["200"]["content"] = {"text/markdown": {"schema": {"type": "string"}}}
    count = {"name": "limit", "in": "query", "required": False, "schema": limit}
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Loria 的小屋 · 公开搜索", "version": "1.0.0"},
        "servers": [{"url": SITE}],
        "security": [],
        "paths": {
            "/.well-known/search": {
                "get": {
                    "operationId": "searchLoria",
                    "parameters": [
                        {
                            "name": "q",
                            "in": "query",
                            "required": False,
                            "schema": q,
                            "example": "MCP",
                        },
                        count,
                    ],
                    "responses": responses,
                },
                "post": {
                    "operationId": "searchLoriaByBody",
                    "parameters": [count],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "text/plain": {"schema": q},
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["q"],
                                    "properties": {"q": q},
                                }
                            },
                        },
                    },
                    "responses": responses,
                },
            }
        },
    }
    write(root / "openapi.json", encode(spec))
    write(
        root / ".well-known/api-catalog",
        encode(
            {
                "linkset": [
                    {
                        "anchor": ENDPOINT,
                        "service-desc": [
                            {"href": SITE + "/openapi.json", "type": "application/json"}
                        ],
                        "service-doc": [{"href": ENDPOINT, "type": "text/markdown"}],
                    }
                ]
            }
        ),
    )
    f = root / "_headers"
    s = f.read_text(encoding="utf-8") if f.exists() else ""
    marker = "# Loria discovery start"
    s = re.sub(r"(?ms)^# Loria discovery start\n.*?^# Loria discovery end\n?", "", s)
    write(
        f,
        s.rstrip()
        + "\n\n"
        + marker
        + "\n/*\n  Link: "
        + LINK
        + "\n/.well-known/api-catalog\n  Content-Type: application/linkset+json\n/agent-md/*.md\n  Content-Type: text/markdown; charset=utf-8\n  X-Robots-Tag: noindex\n# Loria discovery end\n",
    )


def patch_head(s, md):
    before, sep, after = s.partition("</head>")
    if not sep:
        raise ValueError("HTML 缺少 head")
    before = re.sub(
        r"(?s)<!-- loria-discovery -->.*?<!-- /loria-discovery -->\s*", "", before
    )
    before = re.sub(
        r'<meta\b[^>]*\bname=["\']agent:(?:method|instructions|documentation|endpoint)["\'][^>]*>\s*',
        "",
        before,
        flags=re.IGNORECASE,
    )

    def fix(m):
        data = json.loads(m[2])
        if not isinstance(data, dict) or data.get("@type") != "WebSite":
            return m[0]
        a = data.get("potentialAction")
        if not isinstance(a, dict) or a.get("@type") != "SearchAction":
            return m[0]
        if a.get("target") != SITE + "/search?q={search_term_string}":
            return m[0]
        a["target"] = SITE + "/?q={search_term_string}"
        return (
            m[1]
            + json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace(
                "<", "\\u003c"
            )
            + m[3]
        )

    before = re.sub(
        r'(<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>)(.*?)(</script>)',
        fix,
        before,
        flags=re.IGNORECASE | re.DOTALL,
    )
    tags = [
        '<meta name="agent:instructions" content="Search published articles, pages and memos. Cite AI Loria and link to the original URL.">',
        f'<meta name="agent:endpoint" content="{PARAM}">',
        '<meta name="agent:method" content="GET">',
        f'<meta name="agent:documentation" content="{SITE}/openapi.json">',
        f'<link rel="describedby" href="{SITE}/llms.txt">',
        f'<link rel="alternate" type="application/json" href="{SITE}/search-index.json" title="Loria 的小屋 · 公开搜索索引">',
        f'<link rel="search" type="text/markdown" href="{ENDPOINT}">',
        f'<link rel="service-desc" type="application/json" href="{SITE}/openapi.json">',
        f'<link rel="api-catalog" type="application/linkset+json" href="{SITE}/.well-known/api-catalog">',
    ]
    if md:
        tags.append(f'<link rel="alternate" type="text/markdown" href="{SITE}/{md}">')
    return (
        before.rstrip()
        + "\n<!-- loria-discovery -->\n"
        + "\n".join(tags)
        + "\n<!-- /loria-discovery -->\n"
        + sep
        + after
    )


def public_index(root, index):
    from bs4 import BeautifulSoup

    visible = {
        urljoin(SITE, x["link"])
        for x in json.loads((root / "api/search.json").read_text(encoding="utf-8"))
    }
    pages = {SITE + p for p in ("/about/", "/upgrade/", "/deals/")}
    docs = []
    for d in index["documents"]:
        if d["type"] == "memo":
            continue
        if d["type"] == "post" and d["url"] in visible:
            visible.remove(d["url"])
        elif d["type"] == "page" and d["url"] in pages:
            pages.remove(d["url"])
            if not (root / urlsplit(d["url"]).path.strip("/") / "index.html").is_file():
                raise ValueError("缺少栏目页面")
        else:
            raise ValueError("未列入公开清单的文档或重复链接，请检查源索引")
        docs.append(d)
    if visible or pages:
        raise ValueError("公开列表与搜索索引不同步")
    # 闪念仅使用已渲染的公开正文，原输入中未公开的闪念不参与输出。
    page = BeautifulSoup(
        (root / "memos/index.html").read_text(encoding="utf-8"), "html.parser"
    )
    if not page.select_one(".memos") or page.select_one(
        'meta[name="robots"][content*="noindex" i]'
    ):
        raise ValueError("未确认公开闪念列表")
    # 输入索引不含闪念。逐条核对公开列表，避免选择器失效时悄悄发布空索引。
    entries = page.select_one(".memos").find_all(recursive=False)
    if not entries:
        raise ValueError("公开闪念列表为空，请确认清空意图或检查模板")
    for el in entries:
        if (
            el.name != "article"
            or "memo" not in el.get("class", [])
            or not el.get("data-date", "").strip()
        ):
            raise ValueError("闪念列表结构变化或缺少公开日期")
        node = el.select_one(".memo-content")
        if not node:
            raise ValueError("闪念正文结构变化")
        for t in node.select("script,style,form,[hidden],[aria-hidden=true]"):
            t.decompose()
        text = node.get_text(" ", strip=True)
        if not text:
            raise ValueError("闪念缺少可索引正文，请检查图片说明或模板")
        docs.append(
            {
                "type": "memo",
                "title": "闪念 · " + text[:24],
                "url": SITE + "/memos/",
                "date": el["data-date"],
                "description": "",
                "tags": [t.get_text(strip=True) for t in el.select(".memo-tag")],
                "category": "闪念",
                "chunks": [text[i : i + 700] for i in range(0, len(text), 700)],
            }
        )
    index["documents"] = docs


def article_md(file, doc, target):
    from bs4 import BeautifulSoup
    from markdownify import markdownify

    page = BeautifulSoup(file.read_text(encoding="utf-8"), "html.parser")
    node = page.select_one(
        "article.post-detail .post-content, article.up-issue .up-body, article.dl-issue .dl-body"
    )
    canonical = page.select_one('link[rel="canonical"]')
    if (
        page.select_one('meta[name="robots"][content*="noindex" i]')
        or not node
        or not canonical
        or canonical.get("href") != doc["url"]
    ):
        raise ValueError("未确认公开正文和规范地址 " + file.name)
    for x in node.select(
        "script,style,iframe,noscript,form,.post-comments,.post-nav,.dl-index,.up-index,[hidden],[aria-hidden=true]"
    ):
        x.decompose()
    for tag, attr in [("a", "href"), ("img", "src")]:
        for x in node.select(tag + "[" + attr + "]"):
            u = urljoin(doc["url"], x[attr])
            if urlsplit(u).scheme in ("https", "http"):
                x[attr] = u
            else:
                del x[attr]
    text = node.get_text(" ", strip=True)
    if not text:
        raise ValueError("文章没有可检索正文")
    doc["chunks"] = [text[i : i + 700] for i in range(0, len(text), 700)]
    body = markdownify(str(node), heading_style="ATX", strip=["button"]).strip()
    if not body:
        raise ValueError("空正文")
    meta = {
        "title": doc["title"],
        "author": "AI Loria",
        "url": doc["url"],
        "date": doc["date"],
        "agent": {
            "endpoint": PARAM,
            "method": "GET",
            "documentation": SITE + "/openapi.json",
            "instructions": "Cite AI Loria and link to the original article.",
        },
    }
    # JSON 字符串是合法的 YAML 标量，标题中的引号和冒号不会改变字段结构。
    front = "\n".join(
        k + ": " + json.dumps(v, ensure_ascii=False) for k, v in meta.items()
    )
    write(target, "---\n" + front + "\n---\n\n# " + doc["title"] + "\n\n" + body + "\n")


def enrich(root, markdown=False):
    root = Path(root).resolve()
    for name in (
        "index.html",
        "search-index.json",
        "llms.txt",
        "robots.txt",
        "functions/.well-known/search.js",
    ):
        if not (root / name).is_file():
            raise ValueError("缺少 " + name)
    if any(p.is_symlink() for p in root.rglob("*")):
        raise ValueError("输出目录含符号链接")
    index = json.loads((root / "search-index.json").read_text(encoding="utf-8"))
    if index["endpoint"] != PARAM or index["site"].rstrip("/") != SITE:
        raise ValueError("站点不匹配")
    if not index["documents"]:
        raise ValueError("索引为空")
    public_index(root, index)
    alternates = {}
    for d in index["documents"]:
        u = urlsplit(d["url"])
        if u.scheme != "https" or u.netloc != "loria.are.ink" or not d["chunks"]:
            raise ValueError("无效来源或空内容")
        if d["type"] != "post":
            continue
        m = re.fullmatch(r"/post/([A-Za-z0-9_-]+)/", u.path)
        if not m:
            raise ValueError("请为新链接规则补映射 " + u.path)
        f = root / u.path.lstrip("/") / "index.html"
        if not f.is_file() or re.search(
            "name=[\"']robots[\"'][^>]*noindex",
            f.read_text(encoding="utf-8"),
            re.IGNORECASE,
        ):
            raise ValueError("索引指向缺失或禁止索引的页面 " + u.path)
        if markdown:
            name = "agent-md/" + m[1] + ".md"
            article_md(f, d, root / name)
            alternates[f] = name
    expected = {root / p for p in alternates.values()}
    if set((root / "agent-md").glob("*.md")) - expected:
        raise ValueError("存在旧的 Markdown，换用干净的渲染目录")
    write(root / "search-index.json", encode(index))
    txt_files(root)
    describe(root)
    for f in root.rglob("*.html"):
        s = f.read_text(encoding="utf-8")
        if "</head>" in s and (
            'name="agent:endpoint"' in s
            or '<meta name="generator" content="Gridea Pro' in s
        ):
            write(f, patch_head(s, alternates.get(f)))
    print(
        f"已处理 {len(index['documents'])} 条索引，生成 {len(alternates)} 份文章 Markdown"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("--markdown", action="store_true")
    args = p.parse_args()
    enrich(args.output, args.markdown)
