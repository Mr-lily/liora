import argparse
import json
import sys
from pathlib import Path
from .preview import MAX_DOCUMENT_BYTES, preview_doc
from .server import serve
from .workspace import Workspace


def main(argv=None):
    p = argparse.ArgumentParser(description="Liora 离线公开预演版；不连接直播平台。")
    modes = p.add_subparsers(dest="mode")
    srv = modes.add_parser("serve", help="启动本机工作台")
    srv.add_argument("--port", type=int, default=8765)
    modes.add_parser("demo", help="运行不联网的示例")
    imp = modes.add_parser("preview", help="本地解析 Word 并输出 JSON 草稿")
    imp.add_argument("docx", type=Path)
    imp.add_argument("--template", choices=["hotel_v1","annual_card_v1"], default="hotel_v1")
    args = p.parse_args(argv)
    if args.mode in (None, "serve"):
        return serve(getattr(args,"port",8765))
    if args.mode == "demo":
        ws = Workspace()
        ws.add_script(1, False, "欢迎来到示例房间。今天按当前清单介绍。")
        ws.add_faq(1, False, "资料卡放在哪里？", "示例资料卡在说明页的第一栏。", True)
        print(json.dumps({"room_a":ws.state(1,False), "room_b":ws.state(2,False),
                          "known":ws.ask(1,False,"资料卡放在哪里？"),
                          "unknown":ws.ask(1,False,"其他房间的价格呢？")}, ensure_ascii=False, indent=2))
        return
    try:
        with args.docx.open("rb") as inp:
            data = inp.read(MAX_DOCUMENT_BYTES+1)
        result=preview_doc(data,args.template)
    except ModuleNotFoundError:
        p.exit(2,"Word 预览需要先安装 requirements-word.txt。\n")
    except Exception:
        p.exit(2,"读入失败：请检查文件格式、大小与访问权限。\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
