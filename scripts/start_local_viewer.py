#!/usr/bin/env python3
"""
GridScout 6.6kV ローカル閲覧サーバー起動スクリプト (TODO-5: Privateリポジトリ運用対応)
- 外部ネットワークに一切公開せず 127.0.0.1 のみでダッシュボードを起動し、ブラウザを自動で開きます。
"""
import argparse
import http.server
import socket
import socketserver
import threading
import webbrowser
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


class NoCacheHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT_DIR), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        super().end_headers()

    def log_message(self, format, *args):
        pass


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
    parser = argparse.ArgumentParser(description="GridScout 6.6kV ローカル閲覧サーバー")
    parser.add_argument("--port", type=int, default=8765, help="待受ポート (既定: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="ブラウザ自動起動を抑止")
    args = parser.parse_args()

    port = pick_port(args.port)
    with socketserver.TCPServer(("127.0.0.1", port), NoCacheHandler) as httpd:
        actual_port = httpd.server_address[1]
        url = f"http://127.0.0.1:{actual_port}/index.html"
        print("========================================================", flush=True)
        print(" GridScout 6.6kV ローカルダッシュボード起動中", flush=True)
        print(f" URL: {url}", flush=True)
        print(" ※終了するにはこのウィンドウを閉じるか Ctrl+C を押してください", flush=True)
        print("========================================================", flush=True)
        if not args.no_browser:
            threading.Timer(0.6, lambda: webbrowser.open(url)).start()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n停止しました。", flush=True)


if __name__ == "__main__":
    main()
