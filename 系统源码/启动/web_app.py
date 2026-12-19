"""Serve the writing workbench in a local browser using the existing bridge."""
import argparse
import base64
import hashlib
import json
import os
import socket
import threading
import sys
from contextlib import ExitStack
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import sleep
import webbrowser

_SRC_DIR = Path(__file__).resolve().parents[1]
for _sub in ("启动", "核心引擎", "模型与网关", "剧情与过签门禁", "立项与编辑"):
    _p = str(_SRC_DIR / _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

from desktop_v2 import Bridge, ROOT, SRC_DIR
from desktop_state import atomic_bytes
from delivery_v2 import require_exportable_text
from secret_redaction import redact_text
from diagnostics import APP_VERSION
from native_services import MAX_FILE
from workbench import Problem, project_lock, stats, text_export, export_limit

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
MAX_RPC = ((MAX_FILE+2)//3)*4 + 65536
LAUNCHER_PATH = "/_launcher"


class BrowserBridge(Bridge):
    def export_reader(self,args):
        project=self.engine.load(args["pid"])
        if project.get("work_type") == "short_story":
            return self.export_short_story({"pid": project["id"]})
        if not stats(project)["written"]:
            raise Problem("需要有已保存正文才能导出。")
        suffix="-连载正文.txt"
        limit = export_limit(args.get("max_chapters"))
        if limit:
            suffix = f"-前{limit}章.txt"
        text=text_export(project, limit=limit)
        require_exportable_text(project["title"],text)
        return {"saved":True,"name":project["title"]+suffix,"text":text}

    def open_delivery(self,args):
        path=self._verified_delivery_path(args["pid"])
        return {"name":path.name,"contents":base64.b64encode(path.read_bytes()).decode("ascii")}


class LocalHandler(BaseHTTPRequestHandler):
    def _reply(self,status,data,mime="application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        self.end_headers()
        self.wfile.write(data)

    def _json(self,status,data):
        if data.get("ok") is False and "error_info" not in data:
            data = data | {"error_info":{"code":"invalid_request","retryable":False,"requires_user_action":True}}
        self._reply(status,json.dumps(data,ensure_ascii=False,allow_nan=False).encode("utf-8"))

    def send_error(self,code,message=None,explain=None):
        # The stdlib's error page may echo request text before our handler is called.
        self.close_connection=True
        self._json(code,{"ok":False,"error":"本地工作台无法处理此请求。"})

    def do_GET(self):
        if self.headers.get_all("Host")!=[self.server.host_header]:
            self._json(403,{"ok":False,"error":"请使用启动器提供的本地地址。"})
            return
        if self.path==LAUNCHER_PATH:
            self._json(200,self.server.launcher_identity)
            return
        asset=ASSETS.get(self.path.partition("?")[0])
        if asset is None:
            self._json(404,{"ok":False,"error":"页面不存在。"})
            return
        name,mime=asset
        self._reply(200,(SRC_DIR/"desktop_v2_ui"/name).read_bytes(),mime)

    def do_POST(self):
        if (self.headers.get_all("Host")!=[self.server.host_header]
                or self.headers.get_all("Origin")!=[self.server.origin]
                or self.headers.get_all("X-OneClick-Client")!=["browser"]
                or self.headers.get_all("Sec-Fetch-Site") not in (None, ["same-origin"])):
            self._json(403,{"ok":False,"error":"请从本地工作台发起操作。"})
            return
        if self.path!="/api":
            self._json(404,{"ok":False,"error":"操作不存在。"})
            return
        length=self.headers.get("Content-Length","")
        if (self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Length")!=[length]
                or not length.isascii() or not length.isdecimal() or len(length)>9 or not 0<int(length)<=MAX_RPC):
            self._json(413,{"ok":False,"error":"请求为空或超过文件大小限制。"})
            return
        if self.headers.get_content_type()!="application/json":
            self._json(415,{"ok":False,"error":"请求格式不正确。"})
            return
        try:
            self.connection.settimeout(15)
            request=json.loads(self.rfile.read(int(length)))
            if not isinstance(request,dict):
                raise ValueError
        except (ValueError,TimeoutError,RecursionError):
            self._json(400,{"ok":False,"error":"无法读取请求。"})
            return
        service=self.server
        with service.gate:
            if service.stopping:
                return self._json(409,{"ok":False,"error":"墨韵正在退出。"})
            if request.get("method") == "exitInkFlow":
                engine=service.bridge._engine
                if service.pending or (engine and engine.desk.active_jobs()):
                    return self._json(409,{"ok":False,"error":"仍有任务在运行，请先暂停任务，等保存完成后再退出。"})
                service.stopping=True
                try:
                    self._json(200,{"ok":True,"data":{}})
                finally:
                    threading.Thread(target=service.shutdown,daemon=True).start()
                return
            service.pending+=1
        try:
            self._json(200,service.bridge.call(request.get("method"),request.get("args")))
        finally:
            with service.gate:
                service.pending-=1

    def log_message(self, *_):
        pass  # The bridge records diagnostic events without HTTP bodies or credentials.


def workspace_identity(home, demo):
    home=os.path.normcase(str(Path(home).resolve()))
    return {"app":"oneclick-book-web","library":hashlib.sha256(home.encode("utf-8")).hexdigest(),
            "demo":demo,"version":APP_VERSION,"review_contract":2,"resume_to_finish":True,"task_contract":2}


def launcher_identity(bridge):
    return workspace_identity(bridge.home, bridge.demo)


def compatible_workspace(running, expected, port):
    if (not isinstance(running,dict) or running.get("app") != expected["app"]
            or running.get("library") != expected["library"] or running.get("demo") is not expected["demo"]):
        return False
    if running.get("version") != expected["version"]:
        raise Problem(f"此作品库仍由其他版本的网页服务占用（端口 {port}）。请关闭原实例，再启动 {APP_VERSION}。")
    if (running.get("port") != port or any(type(running.get(key)) is not type(value)
            or running[key] != value for key, value in expected.items())):
        raise Problem(f"端口 {port} 的工作台接口版本不匹配。请关闭原实例，再启动墨韵。")
    return True


def port_file(home):
    return Path(home)/"data"/"oneclick-web.port"


def listening_port(home):
    """Only a local hint. Always authenticate the workspace and contract on /_launcher."""
    try:
        with port_file(home).open("rb") as stream:
            raw=stream.read(6)
        if raw.isdigit() and len(raw)<=5 and 0<int(raw)<=65535:
            return int(raw)
    except OSError:
        pass
    return None


def existing_workspace(bridge,port):
    if not port:
        return None
    expected=launcher_identity(bridge)
    for attempt in range(4):
        if attempt:
            sleep(.2)
        connection=HTTPConnection("127.0.0.1",port,timeout=.25)
        try:
            connection.request("GET",LAUNCHER_PATH)
            response=connection.getresponse()
            if response.status==200:
                running = json.loads(response.read(2048))
                if compatible_workspace(running, expected, port):
                    return f"http://127.0.0.1:{port}"
        except (OSError,HTTPException,ValueError):
            continue
        finally:
            connection.close()
    return None


class LocalWebServer(ThreadingHTTPServer):
    # Windows permits two HTTPServer instances to share a listening port with SO_REUSEADDR.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def local_server(bridge,port):
    server=LocalWebServer(("127.0.0.1",port),LocalHandler)
    server.host_header=f"127.0.0.1:{server.server_port}"
    server.origin=f"http://{server.host_header}"
    server.gate=threading.Lock()
    server.pending=0
    server.stopping=False
    server.bridge=bridge
    server.launcher_identity=launcher_identity(bridge) | {"port":server.server_port}
    return server


def start_local_server(bridge, port, *, allow_fallback=True):
    try:
        return local_server(bridge, port)
    except OSError:
        if not allow_fallback or port == 0:
            raise
        for candidate in range(port + 1, min(65535, port + 20)):
            try:
                return local_server(bridge, candidate)
            except OSError:
                continue
        return local_server(bridge, 0)


def open_page(url):
    if not webbrowser.open(url) and getattr(sys,"frozen",False):
        import ctypes
        ctypes.windll.user32.MessageBoxW(None,"请在浏览器中打开 "+url,"墨韵 InkFlow",64)


def main():
    parser=argparse.ArgumentParser(description="墨韵 InkFlow 社区版")
    parser.add_argument("--port",type=int,default=8775)
    parser.add_argument("--home",type=Path,default=ROOT)
    parser.add_argument("--demo",action="store_true",help="使用隔离作品库和离线模拟模型")
    parser.add_argument("--no-browser",action="store_true")
    args=parser.parse_args()
    if getattr(sys,"frozen",False):
        args.home=Path(sys.executable).resolve().parent
    if not 0<=args.port<=65535:
        parser.error("端口应在 0–65535 之间。")
    home=args.home.resolve()
    try:
        if args.demo:
            from desktop_v2_mock import MockProvider

            bridge=BrowserBridge(home/"演示",demo=True,provider=MockProvider(),retry_delays=())
        else:
            bridge=BrowserBridge(home)
        with ExitStack() as resources:
            try:
                resources.enter_context(project_lock(bridge.home/"data"/"oneclick-desktop",timeout=0))
            except Problem:
                candidates = range(args.port, min(65536, args.port + 20)) if args.port else ()
                for candidate_port in dict.fromkeys([listening_port(bridge.home), *candidates]):
                    if existing:=existing_workspace(bridge,candidate_port):
                        print(existing,flush=True)
                        if not args.no_browser:
                            open_page(existing)
                        return
                raise Problem("此作品库已由桌面版或另一个网页服务打开。关闭该实例后再启动。") from None
            server=resources.enter_context(start_local_server(bridge,args.port))
            # Publish the actual bound port while holding the exclusive workspace lock.
            port_path=port_file(bridge.home)
            atomic_bytes(port_path,str(server.server_port).encode("ascii"))
            resources.callback(port_path.unlink,missing_ok=True)
            bridge.diagnostic_log.record("app_opened",operation="browser")
            print(server.origin,flush=True)
            if not args.no_browser:
                open_page(server.origin)
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except (Problem,OSError) as exc:
        if getattr(sys,"frozen",False):
            raise
        parser.exit(1,f"网页启动失败：{redact_text(str(exc))}\n")


if __name__=="__main__":
    main()
