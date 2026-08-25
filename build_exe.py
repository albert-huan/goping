"""
build_exe.py - 在 venv 虚拟环境中将 goping.py 打包为 Windows 可执行文件 (exe)。

用法:
    python build_exe.py

脚本会:
    1. 在项目内创建/复用 venv 虚拟环境（venv/ 目录）。
    2. 在 venv 中安装 requirements.txt 与 PyInstaller（若缺失）。
    3. 使用项目内的 app_icon.ico 作为图标（存在时）。
    4. 调用 PyInstaller 生成单文件 exe，输出到 dist/ 目录。
"""

import os
import subprocess
import sys


def venv_python(root: str) -> str:
    """返回 venv 内的 python 解释器路径（Windows 用 Scripts/python.exe）。"""
    if os.name == "nt":
        return os.path.join(root, "venv", "Scripts", "python.exe")
    return os.path.join(root, "venv", "bin", "python")


def ensure_venv(root: str) -> str:
    """确保 venv 存在并返回其 python 路径。"""
    py = venv_python(root)
    if not os.path.isfile(py):
        print("[信息] 创建虚拟环境 venv/ ...")
        subprocess.check_call([sys.executable, "-m", "venv", os.path.join(root, "venv")])
        # 升级 pip
        subprocess.check_call([py, "-m", "pip", "install", "--upgrade", "pip"])
    return py


def install_in_venv(py: str, root: str) -> None:
    """在 venv 中安装依赖与 PyInstaller。"""
    req = os.path.join(root, "requirements.txt")
    if os.path.isfile(req):
        print("[信息] 安装 requirements.txt 依赖 ...")
        subprocess.check_call([py, "-m", "pip", "install", "-r", req])

    # 确保 PyInstaller 已安装
    try:
        subprocess.check_call([py, "-c", "import PyInstaller"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        print("[信息] 安装 PyInstaller ...")
        subprocess.check_call([py, "-m", "pip", "install", "pyinstaller"])


def main() -> None:
    root = os.path.dirname(os.path.abspath(__file__))
    entry = os.path.join(root, "goping.py")
    if not os.path.isfile(entry):
        print(f"[错误] 未找到入口文件: {entry}")
        sys.exit(1)

    py = ensure_venv(root)
    install_in_venv(py, root)

    cmd = [
        py, "-m", "PyInstaller",
        "--onefile",          # 打包为单个 exe 文件
        "--windowed",         # 无控制台窗口（GUI 程序）
        "--clean",            # 清理临时文件
        "--name", "GoPing",   # 输出文件名
        entry,
    ]

    icon = os.path.join(root, "app_icon.ico")
    if os.path.isfile(icon):
        cmd += ["--icon", icon]

    print("开始打包...")
    subprocess.check_call(cmd)
    print(f"\n[完成] exe 已生成到: {os.path.join(root, 'dist', 'GoPing.exe')}")


if __name__ == "__main__":
    main()
