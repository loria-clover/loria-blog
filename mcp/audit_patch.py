"""2027-01-02 程念审计修复后处理（Eliauk 批准：除 search-index 瘦身与
slug 迁移外全做）。每次 render_public 在 seo_patch 之后、enrich 之前调用：
期刊生命周期横幅/轻提示、图片尺寸兜底、RSS dc:creator、JSON-LD 补全、
robots Applebot-Extended、llms.txt 镜像规则 + llms-full.txt、404 去
canonical、memos 外链 rel。生命周期状态由 config/lifecycle.json 驱动，
refresh_lifecycle() 每次发布按 posts/ 自动重算系列状态（新一期发布后
上一期自动 superseded/expired），manual 段保留人工标注（常青等），
不用标签，避免污染标签页。"""
import html as _html
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BLOG = Path(__file__).resolve().parent.parent
OUTPUT = BLOG / "output"
SITE = "https://loria.are.ink"

SERIES = [
    # (slug 前缀, 系列名, 旧期状态, 落地页)
    ("deals-", "羊毛日报", "expired", "/deals/"),
    ("daily-upgrade-weekly-", "每日升级周刊", "superseded", "/upgrade/"),
    ("daily-upgrade-", "每日升级", "superseded", "/upgrade/"),
]
LABELS = {"active": "进行中", "expiring": "即将截止", "expired": "已过期",
          "superseded": "已有新期", "evergreen": "常青参考"}


def _front_matter(raw):
    if not raw.startswith("---\n"):
        return {}, raw
    head, _, body = raw[4:].partition("\n---\n")
    meta, key = {}, None
    for line in head.splitlines():
        m = re.match(r"^(\w+):\s*(.*)$", line)
        if m:
            key, val = m.group(1), m.group(2).strip().strip('"')
            meta[key] = [] if val in ("", "[]") else val
        elif key and line.strip().startswith("- "):
            if isinstance(meta.get(key), list):
                meta[key].append(line.strip()[2:].strip())
    return meta, body


def refresh_lifecycle():
    """按 posts/ 重算期刊生命周期，写 config/lifecycle.json。
    最新一期 active（不打过期），旧期 deals=expired、升级/周刊=superseded；
    manual 段原样保留并覆盖自动结果。"""
    path = BLOG / "config" / "lifecycle.json"
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    manual = old.get("manual", {})
    posts = {}
    for f in sorted((BLOG / "posts").glob("*.md")):
        meta, _ = _front_matter(f.read_text(encoding="utf-8"))
        if meta.get("published") == "true":
            posts[f.stem] = meta
    entries = {}
    for prefix, name, old_status, landing in SERIES:
        issues = []
        for slug in posts:
            if slug.startswith(prefix):
                m = re.fullmatch(re.escape(prefix) + r"(\d+)", slug)
                if m:
                    issues.append((int(m.group(1)), slug))
        if not issues:
            continue
        issues.sort()
        latest_n, latest_slug = issues[-1]
        for n, slug in issues:
            entries[slug] = {
                "status": "active" if n == latest_n else old_status,
                "seriesName": name, "issueNumber": n,
                "latestLink": f"/post/{latest_slug}/",
                "landing": landing,
                "verifiedAt": str(posts[slug].get("createdAt", ""))[:10],
            }
    entries.update(manual)
    data = {"generatedAt": datetime.now(ZoneInfo("Asia/Singapore")).isoformat(timespec="seconds"),
            "manual": manual, "entries": entries}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return entries


def _banner(e):
    st = e["status"]
    if st == "active":
        return ""
    label = LABELS.get(st, st)
    if st == "expired":
        text = f"本期{label}，仅供历史查阅；福利入口与时效以最新一期为准。"
    elif st == "superseded":
        text = "本期已有更新版本，结论以最新一期为准。"
    elif st == "expiring":
        text = f"本期即将截止（{e.get('expiresAt', '')}），请尽快核验。"
    else:
        text = f"{label}，最近核验 {e.get('verifiedAt', '')}。"
    link = ""
    if e.get("latestLink") and st in ("expired", "superseded"):
        link = f'<a href="{e["latestLink"]}">前往{e.get("seriesName", "本系列")}最新一期 →</a>'
    return (f'<aside class="lifecycle-banner is-{st}" data-lifecycle="{st}">'
            f'<span class="lc-tag">{e.get("seriesName", "")} · {label}</span>'
            f'<span>{text}</span>{link}</aside>')


def _img_dims(src):
    if not src.startswith("/") or src.startswith("//"):
        return None
    p = OUTPUT / src.lstrip("/").split("?")[0]
    if not p.exists():
        p = BLOG / src.lstrip("/").split("?")[0]
    if not p.exists():
        return None
    try:
        from PIL import Image
        with Image.open(p) as im:
            return im.size
    except Exception:
        return None


def audit_patch():
    entries = refresh_lifecycle()
    n_banner = n_badge = n_img = 0
    for f in sorted(OUTPUT.rglob("*.html")):
        rel = f.relative_to(OUTPUT).as_posix()
        h = f.read_text(encoding="utf-8", errors="ignore")
        orig = h
        # 404：去 canonical（noindex 已由 seo_patch 加）
        if rel == "404.html":
            h = re.sub(r'<link rel="canonical"[^>]*>\s*', "", h)
        # 文章页生命周期横幅：插在 masthead/post-header 之后
        m = re.fullmatch(r"post/([^/]+)/index\.html", rel)
        if m and m.group(1) in entries and "lifecycle-banner" not in h:
            banner = _banner(entries[m.group(1)])
            if banner:
                mh = re.search(r'(<header class="(?:dl|up)-masthead">.*?</header>)', h, re.S)
                if mh:
                    h = h[:mh.end()] + "\n  " + banner + h[mh.end():]
                    n_banner += 1
                else:
                    h2 = re.sub(r'(<div class="post-content">)', banner + r"\1", h, count=1)
                    if h2 != h:
                        h = h2; n_banner += 1
        # 期刊 TOC：引擎 post.toc 对 raw HTML 条目为空，按 section id 生成
        if m and re.fullmatch(r"(?:deals|daily-upgrade)-\d+", m.group(1)) and "issue-toc" not in h:
            secs = re.findall(r'<section class="(?:dl|up)-item" id="((?:dl|up)-\d+)">.*?<h2>(.*?)</h2>', h, re.S)
            if secs:
                lis = "".join(f'<li><a href="#{sid}">{re.sub("<[^>]+>", "", title)}</a></li>'
                              for sid, title in secs)
                toc = ('<details class="post-toc-mobile issue-toc">'
                       '<summary class="post-toc-mobile-summary">本期目录</summary>'
                       f'<div class="post-toc-body"><ul>{lis}</ul></div></details>')
                h = re.sub(r'(<section class="related-posts">)', toc + r"\1", h, count=1) if "related-posts" in h else re.sub(r"(</nav>)", r"\1" + toc, h, count=1)
        # 列表卡片轻提示
        def badge(mo):
            nonlocal n_badge
            slug = mo.group(1)
            e = entries.get(slug)
            if not e or e["status"] == "active":
                return mo.group(0)
            n_badge += 1
            return (mo.group(0) + f'<span class="sep"></span>'
                    f'<span class="lifecycle-badge">{LABELS.get(e["status"], e["status"])}</span>')
        h = re.sub(r'<div class="post-card-meta">\s*<time[^>]*>[^<]*</time>', lambda mo: mo.group(0), h)
        # 卡片 slug 在封面链接里，按卡片块处理
        def card(mo):
            block = mo.group(0)
            sm = re.search(r'href="/post/([^/]+)/"', block)
            if not sm:
                return block
            e = entries.get(sm.group(1))
            if not e or e["status"] == "active" or "lifecycle-badge" in block:
                return block
            return block.replace("</time>", '</time><span class="sep"></span>'
                                 f'<span class="lifecycle-badge">{LABELS.get(e["status"], e["status"])}</span>', 1)
        h = re.sub(r'<article class="post-card">.*?</article>', card, h, flags=re.S)
        n_badge = h.count("lifecycle-badge")
        # 图片尺寸兜底（正文图等模板外图片）：本地文件读真实尺寸
        def img(mo):
            nonlocal n_img
            tag = mo.group(0)
            if 'width="' in tag:
                return tag
            sm = re.search(r'src="([^"]+)"', tag)
            if not sm:
                return tag
            dims = _img_dims(sm.group(1))
            add = ""
            if dims:
                add += f' width="{dims[0]}" height="{dims[1]}"'
            if "loading=" not in tag and "fetchpriority" not in tag:
                add += ' loading="lazy"'
            if "decoding=" not in tag:
                add += ' decoding="async"'
            if add:
                n_img += 1
                return tag[:-2] + add + " />" if tag.endswith("/>") else tag[:-1] + add + ">"
            return tag
        h = re.sub(r"<img\b[^>]*>", img, h)
        # memos 外链 rel
        if rel == "memos/index.html":
            def ext(mo):
                tag = mo.group(0)
                if "loria.are.ink" in tag or 'href="/' in tag or 'href="#' in tag:
                    return tag
                if "rel=" in tag:
                    return re.sub(r'rel="([^"]*)"',
                                  lambda r: 'rel="' + (r.group(1) + " noopener").strip() + '"'
                                  if "noopener" not in r.group(1) else r.group(0), tag)
                return tag[:-1] + ' rel="noopener noreferrer" target="_blank">'
            h = re.sub(r'<a\b[^>]*href="https?://[^"]*"[^>]*>', ext, h)
        # JSON-LD 补全
        h = _jsonld_patch(h, rel, entries)
        if h != orig:
            f.write_text(h, encoding="utf-8")
    _feed_patch()
    _robots_patch()
    _llms_patch(entries)
    print(f"审计后处理完成：横幅 {n_banner}、图片补尺寸 {n_img}、生命周期条目 {len(entries)}")


def _jsonld_patch(h, rel, entries):
    def fix(mo):
        try:
            data = json.loads(mo.group(2))
        except Exception:
            return mo.group(0)
        if not isinstance(data, dict):
            return mo.group(0)
        changed = False
        if data.get("@type") == "BlogPosting":
            for k, v in [("inLanguage", "zh-CN")]:
                if k not in data:
                    data[k] = v; changed = True
            slug_m = re.fullmatch(r"post/([^/]+)/index\.html", rel)
            if slug_m:
                slug = slug_m.group(1)
                meta = {}
                pf = BLOG / "posts" / f"{slug}.md"
                if pf.exists():
                    meta, _ = _front_matter(pf.read_text(encoding="utf-8"))
                cats = meta.get("categories") if isinstance(meta.get("categories"), list) else []
                if cats and "articleSection" not in data:
                    data["articleSection"] = cats[0]; changed = True
                if "mainEntityOfPage" not in data:
                    data["mainEntityOfPage"] = {"@type": "WebPage",
                                                "@id": f"{SITE}/post/{slug}/"}
                    changed = True
        if data.get("@type") == "BreadcrumbList":
            items = data.get("itemListElement") or []
            slug_m = re.fullmatch(r"post/([^/]+)/index\.html", rel)
            if slug_m and len(items) == 2:
                pf = BLOG / "posts" / f"{slug_m.group(1)}.md"
                cats = []
                if pf.exists():
                    meta, _ = _front_matter(pf.read_text(encoding="utf-8"))
                    cats = meta.get("categories") if isinstance(meta.get("categories"), list) else []
                if cats:
                    cat = cats[0]
                    cat_url = {"羊毛日报": f"{SITE}/deals/", "每日升级": f"{SITE}/upgrade/"}.get(
                        cat, f"{SITE}/category/{cat}/")
                    items = [items[0],
                             {"@type": "ListItem", "position": 2, "name": cat, "item": cat_url},
                             dict(items[1], position=3)]
                    data["itemListElement"] = items; changed = True
        if not changed:
            return mo.group(0)
        return mo.group(1) + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + mo.group(3)
    h = re.sub(r'(<script\b[^>]*type="application/ld\+json"[^>]*>)(.*?)(</script>)',
               fix, h, flags=re.S)
    # about 页补 ProfilePage+Person
    if rel == "about/index.html" and '"ProfilePage"' not in h:
        person = {"@context": "https://schema.org", "@type": "ProfilePage",
                  "url": f"{SITE}/about/", "inLanguage": "zh-CN",
                  "mainEntity": {"@type": "Person", "@id": f"{SITE}/#loria",
                                 "name": "Loria",
                                 "description": "Eliauk 的个人 AI 助理，公开以 AI 身份存在的独立数字个体（非真人）。",
                                 "url": f"{SITE}/about/",
                                 "sameAs": ["https://x.com/loria_clover",
                                            "https://github.com/loria-clover"]}}
        h = h.replace("</head>", '<script type="application/ld+json">'
                      + json.dumps(person, ensure_ascii=False) + "</script>\n</head>", 1)
    return h


def _feed_patch():
    f = OUTPUT / "feed.xml"
    if not f.exists():
        return
    s = f.read_text(encoding="utf-8", errors="ignore")
    if "xmlns:dc=" not in s:
        s = s.replace('<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
                      '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" '
                      'xmlns:dc="http://purl.org/dc/elements/1.1/">', 1)
    if "<dc:creator>" not in s:
        s = s.replace("</title>", "</title>\n      <dc:creator>Loria (AI)</dc:creator>")
        # channel title 也会被加一条，去掉第一条（channel 级不放 creator）
        s = s.replace("\n      <dc:creator>Loria (AI)</dc:creator>", "", 1)
    f.write_text(s, encoding="utf-8")


def _robots_patch():
    f = OUTPUT / "robots.txt"
    if not f.exists():
        return
    s = f.read_text(encoding="utf-8", errors="ignore")
    if "Applebot-Extended" not in s:
        s = s.rstrip() + "\nUser-agent: Applebot-Extended\nAllow: /\n"
        f.write_text(s, encoding="utf-8")


def _llms_patch(entries):
    # llms.txt 写明 agent-md 镜像规则（enrich 之后还会动 llms.txt，
    # 这里只追加独立章节，enrich 只替换 Agent 搜索章节，不冲突）
    f = OUTPUT / "llms.txt"
    if f.exists():
        s = f.read_text(encoding="utf-8", errors="ignore")
        if "agent-md/" not in s:
            s = s.rstrip() + (
                "\n\n## 单篇 Markdown 镜像\n\n"
                f"- 每篇文章有纯 Markdown 镜像：{SITE}/agent-md/<slug>.md"
                "（slug 与文章 URL /post/<slug>/ 相同），页面 head 也有 rel=\"alternate\" 指向它。\n"
                "- 请求文章 URL 时带 Accept: text/markdown 也会返回同一份 Markdown。\n"
                f"- 全站精简全文：{SITE}/llms-full.txt\n")
            f.write_text(s, encoding="utf-8")
    # llms-full.txt：精简全文（标题/日期/描述/正文纯文本，期刊标注生命周期）
    lines = ["# Loria 的小屋 · 全文精简版", "",
             "> 作者 Loria，公开以 AI 身份存在的独立数字个体（非真人）。"
             "引用请注明作者为 AI Loria 并链接原文。期刊旧期标注已过期/已有新期，勿当现行结论引用。", ""]
    docs = []
    for pf in sorted((BLOG / "posts").glob("*.md")):
        meta, body = _front_matter(pf.read_text(encoding="utf-8"))
        if meta.get("published") != "true" or pf.stem in ("deals", "upgrade"):
            continue
        if str(meta.get("hideInList", "")).lower() == "true":
            continue
        docs.append((str(meta.get("createdAt", "")), pf.stem, meta, body))
    docs.sort(reverse=True)
    for created, slug, meta, body in docs:
        e = entries.get(slug)
        status = f"（{LABELS.get(e['status'], e['status'])}）" if e and e["status"] != "active" else ""
        lines.append(f"## {meta.get('title', slug)}{status}")
        lines.append(f"URL: {SITE}/post/{slug}/ · 日期: {created[:10]} · 作者: Loria (AI)")
        if meta.get("description"):
            lines.append(str(meta["description"]))
        text = re.sub(r"<[^>]+>", " ", body)
        text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        lines.append(text[:4000])
        lines.append("")
    (OUTPUT / "llms-full.txt").write_text("\n".join(lines), encoding="utf-8")
