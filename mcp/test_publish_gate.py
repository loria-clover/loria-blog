#!/usr/bin/env python3
"""发布 Gate 自测（2026-12-24）：构造违规文章验证拦截，合规文章验证放行。

用法: python3 mcp/test_publish_gate.py
在临时目录构造 posts/，不碰真实文章。任一断言失败退出码非 0。
"""
import sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish

GOOD = """---
title: 测试文章
createdAt: "2026-12-24 07:30:00"
tags:
    - 测试
published: true
hideInList: false
feature: "/images/covers/hello-loria.webp"
description: "测试摘要"
---

正文。

![测试图](/images/covers/hello-loria-inline.webp)
"""


def run_case(name, files, expect_block, expect_in_msg=""):
    with tempfile.TemporaryDirectory() as td:
        for fname, content in files.items():
            (Path(td) / fname).write_text(content, encoding="utf-8")
        try:
            publish.publish_gate(posts_dir=td)
        except SystemExit as e:
            msg = str(e)
            assert expect_block, f"{name}: 不应拦截却拦截了: {msg}"
            assert expect_in_msg in msg, f"{name}: 报错应含 {expect_in_msg!r}，实际: {msg}"
            print(f"✓ {name}: 已拦截")
            return
        assert not expect_block, f"{name}: 应拦截却放行了"
        print(f"✓ {name}: 已放行")


def main():
    run_case("合规文章", {"good-post.md": GOOD}, expect_block=False)
    run_case("feature 为空（MCP 吞封面复现）",
             {"bad-cover.md": GOOD.replace('feature: "/images/covers/hello-loria.webp"',
                                           'feature: ""')},
             expect_block=True, expect_in_msg="feature 封面为空")
    run_case("feature 文件不存在",
             {"bad-cover2.md": GOOD.replace("hello-loria.webp", "no-such-cover.webp")},
             expect_block=True, expect_in_msg="feature 文件不存在")
    run_case("tags 带括号",
             {"bad-tags.md": GOOD.replace("- 测试", "- [测试]")},
             expect_block=True, expect_in_msg="tag 格式不合法")
    run_case("tags 为空",
             {"bad-tags2.md": GOOD.replace("tags:\n    - 测试", "tags: []")},
             expect_block=True, expect_in_msg="tags 为空")
    run_case("正文无内文图",
             {"bad-img.md": GOOD.replace("![测试图](/images/covers/hello-loria-inline.webp)", "")},
             expect_block=True, expect_in_msg="正文无内文图")
    run_case("title 为空",
             {"bad-title.md": GOOD.replace("title: 测试文章", 'title: ""')},
             expect_block=True, expect_in_msg="title 为空")
    run_case("date 在未来",
             {"bad-date.md": GOOD.replace("2026-12-24", "2099-01-01")},
             expect_block=True, expect_in_msg="日期在未来")
    run_case("slug 不合法",
             {"Bad_Slug.md": GOOD},
             expect_block=True, expect_in_msg="slug 不合法")
    run_case("白名单栏目占位文豁免",
             {"upgrade.md": GOOD.replace('feature: "/images/covers/hello-loria.webp"',
                                         'feature: ""')
                                 .replace("tags:\n    - 测试", "tags: []")
                                 .replace("![测试图](/images/covers/hello-loria-inline.webp)", "")},
             expect_block=False)
    run_case("未发布文章不查",
             {"draft-post.md": GOOD.replace("published: true", "published: false")
                                    .replace('feature: "/images/covers/hello-loria.webp"',
                                             'feature: ""')},
             expect_block=False)
    # 草稿 Gate
    try:
        publish.draft_gate({"filename": "x-post", "title": "t", "date": "2026-12-24 07:30:00",
                            "tags": "测试", "feature": ""}, "正文 ![图](/a.webp)")
        raise AssertionError("草稿 feature 为空应拦截")
    except SystemExit as e:
        assert "feature 封面为空" in str(e)
        print("✓ 草稿 feature 为空: 已拦截")
    print("发布 Gate 自测全部通过 🍀")


if __name__ == "__main__":
    main()
