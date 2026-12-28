"""只读审查已提交的本地补丁。默认本地预览，明确授权后才请求模型。"""
import argparse
import json
import subprocess

from reviewlab.team_model import review


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo", required=True, help="受信本地 Git 仓库")
    parser.add_argument("--base", required=True, help="目标分支、标签或 SHA")
    parser.add_argument("--head", default="HEAD", help="候选分支或 SHA，默认 HEAD")
    parser.add_argument("--send-approved", metavar="DIGEST", help="核对完整请求后输入精确摘要，可能计费")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出预览或可导入 cr.py 的发现记录")
    args = parser.parse_args()
    try:
        data = review(args.repo, args.base, args.head, args.send_approved)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        if type(exc) is ValueError and str(exc).isprintable():
            parser.error(str(exc))
        parser.error("无法读取 UTF-8 补丁或 Git 元数据，已停止。")
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif data.get("preview"):
        body = data["request"]
        print("本地预览，未联网。请检查每个文件、上下文及目标服务，确认具有外发权限。")
        print(f"base {data['base']}   head {data['head']}   merge-base {data['merge_base']}")
        print("服务", data["endpoint"] or "未设置，设置 PR_LAB_BASE_URL 后重新预览。")
        print(f"模型 {body['model']}，非流式，上限 {body['max_tokens']} tokens。")
        print(body["messages"][0]["content"])
        for item in json.loads(body["messages"][1]["content"]):
            print(f"\n{item['path']}  新增行号 {item['added_lines']}")
            print(item["patch"].replace("\r", "\\r"))
        if data["digest"]:
            print("请求摘要", data["digest"])
    else:
        print("模型意见尚未验证，未投票、未合并。")
        print("候选", data["head"], "发现", len(data["findings"]))
        for row in data["findings"]:
            print(f"{row['path']}:{row['line']}  {row['issue']}\n  依据 {row['evidence']}\n  测试 {row['test']}")


if __name__ == "__main__":
    main()
