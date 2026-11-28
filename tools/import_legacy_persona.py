"""Extract a constant from a user-owned Python file without executing it."""
import argparse
import ast
from pathlib import Path


def extract_prompt(source: Path) -> str:
    tree = ast.parse(source.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "SYSTEM_PROMPT"
            for target in node.targets
        ):
            value = ast.literal_eval(node.value)
            if not isinstance(value, str):
                raise ValueError("SYSTEM_PROMPT が文字列ではありません")
            return value
    raise ValueError("SYSTEM_PROMPT が見つかりません")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, default=Path("personas/host_a_private.md"))
    args = parser.parse_args()
    text = extract_prompt(args.source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8")
    print(f"保存: {args.output} ({len(text)}文字)。配信に使う前に内容を確認してください。")
