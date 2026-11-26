"""将可独立安装的视频工具打包，不包含用户素材、模型或开发虚拟环境。"""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def main():
    root = Path(__file__).resolve().parents[1]
    files = [
        root / path
        for path in (
            "README.md",
            "setup-video.cmd",
            "tools/video2recipe.cmd",
            "RecipeCards/__init__.py",
            "RecipeCards/model.py",
            "tools/video2recipe/requirements.txt",
        )
    ]
    files.extend(sorted((root / "tools/video2recipe").glob("*.py")))
    dest = root / "dist/RecipeCards-video-tools.zip"
    dest.parent.mkdir(exist_ok=True)
    with ZipFile(dest, "w", ZIP_DEFLATED) as package:
        for path in files:
            package.write(path, path.relative_to(root))
    print(dest)


if __name__ == "__main__":
    main()
