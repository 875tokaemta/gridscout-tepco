#!/usr/bin/env python3
"""
GridScout 6.6kV ローカル閲覧サーバー起動スクリプト (Privateリポジトリ運用対応)
- 起動時に自動で最新データを GitHub から取得 (git pull --ff-only)
- 外部ネットワークに一切公開せず 127.0.0.1 のみでマルチスレッドHTTPサーバーを起動し、ブラウザを自動で開きます。
"""
import argparse
import http.server
import socket
import subprocess
import threading
import webbrowser
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
PORTABLE_GIT = ROOT_DIR.parent / ".tools" / "git" / "cmd" / "git.exe"


class NoCacheHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT_DIR), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        super().end_headers()

    def log_message(self, format, *args):
        pass


def auto_pull_latest() -> None:
    git_cmd = str(PORTABLE_GIT) if PORTABLE_GIT.exists() else "git"
    try:
        print("最新データをGitHubから確認中...", flush=True)
        res = subprocess.run(
            [git_cmd, "-C", str(ROOT_DIR), "pull", "--ff-only", "origin", "main"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if res.returncode == 0:
            msg = (res.stdout or "").strip().splitlines()[-1] if (res.stdout or "").strip() else "OK"
            print(f"最新データ同期完了: {msg}", flush=True)
        else:
            print("※オフラインまたは同期スキップ（ローカル保存済データで起動します）", flush=True)
    except Exception:
        print("※同期スキップ（ローカル保存済データで起動します）", flush=True)


def pick_port(preferred: int) -> int:
    for p in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return 0


def main() -> None:
    default_port = 8766 if "kepco" in ROOT_DIR.name.lower() else 8765
    parser = argparse.ArgumentParser(description="GridScout 6.6kV ローカル閲覧サーバー")
    parser.add_argument("--port", type=int, default=default_port, help=f"待受ポート (既定: {default_port})")
    parser.add_argument("--no-browser", action="store_true", help="ブラウザ自動起動を抑止")
    parser.add_argument("--no-pull", action="store_true", help="起動時の自動git pullを抑止")
    args = parser.parse_args()

    if not args.no_pull:
        auto_pull_latest()

    port = pick_port(args.port)
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), NoCacheHandler) as httpd:
        actual_port = httpd.server_address[1]
        url = f"http://127.0.0.1:{actual_port}/index.html"
        label = "関電版 (KEPCO)" if "kepco" in ROOT_DIR.name.lower() else "東電版 (TEPCO)"
        print("========================================================", flush=True)
        print(f" GridScout 6.6kV {label} ローカルダッシュボード起動中", flush=True)
        print(f" URL: {url}", flush=True)
        print(" ※ブラウザが自動で開かない場合は、上のURLをブラウザへ貼り付けてください", flush=True)
        print(" ※閲覧中は、この黒いウィンドウを閉じずにそのままにしてください", flush=True)
        print("========================================================", flush=True)
        if not args.no_browser:
            threading.Timer(0.6, lambda: webbrowser.open(url)).start()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n停止しました。", flush=True)


if __name__ == "__main__":
    main()
