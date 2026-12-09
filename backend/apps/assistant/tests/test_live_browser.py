"""用正式构建、同源代理、真实 Session 和隔离 MySQL 检查内置助手。"""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time
from unittest import skipUnless
from unittest.mock import patch
from urllib.request import urlopen

from django.test import LiveServerTestCase, override_settings
from .test_mysql_roles import seed


@skipUnless(os.environ.get("MBOSS_ASSIST_BROWSER_DIST"), "需显式指定本次前端构建目录。")
@override_settings(ALLOWED_HOSTS=["localhost", "127.0.0.1", "testserver"])
class AssistantBrowserTest(LiveServerTestCase):
    host = "127.0.0.1"

    @patch("apps.assistant.services.provider.general_answer", return_value="可以读《海底两万里》。")
    def test_workbench_and_feedback(self, general_answer):
        pwd = secrets.token_urlsafe(24)
        seed(pwd)
        root = Path(__file__).resolve().parents[4]
        front = root / "frontend"
        node = Path("E:/MBOSS/.tools/node-v24.22.2-win-x64/node.exe")
        dist = Path(os.environ["MBOSS_ASSIST_BROWSER_DIST"]).resolve()
        assert (dist / "index.html").is_file()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0)); port=sock.getsockname()[1]
        base=f"http://127.0.0.1:{port}"
        env={**os.environ,"MBOSS_API_TARGET":self.live_server_url,"MBOSS_FRONTEND_URL":base,
             "MBOSS_E2E_ADMIN_PASSWORD":pwd, "MBOSS_ASSIST_BROWSER_PASSWORD":pwd}
        proc=subprocess.Popen([str(node), str(front/"node_modules/vite/bin/vite.js"),"preview","--outDir",str(dist),"--port",str(port),"--strictPort"],
                              cwd=front,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            for _ in range(50):
                if proc.poll() is not None: self.fail("隔离浏览器服务提前退出")
                try:
                    with urlopen(base+"/api/infra/health/",timeout=2) as res:
                        if res.status==200:break
                except OSError:time.sleep(.2)
            else:self.fail("隔离页面无法连接后端")
            result=subprocess.run([str(node),str(front/"node_modules/playwright/cli.js"),"test","assistant-live.spec.ts",
                                   "--reporter=line"],cwd=front,env=env,capture_output=True,
                                  timeout=130,encoding="utf-8",errors="replace")
            print(result.stdout)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual([row.args for row in general_answer.call_args_list], [("推荐一本科幻小说",)] * 2)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=12)
