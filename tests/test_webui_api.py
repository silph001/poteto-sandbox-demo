from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from src.webui.app import create_server


def test_webui_http_lifecycle(tmp_path: Path) -> None:
    server = create_server("127.0.0.1", 0, tmp_path / "web.db")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/healthz") as resp:
            assert resp.status == 200
            health = json.loads(resp.read().decode("utf-8"))
            assert health["status"] == "ok"
            assert health["version"] == "0.1.0"
            assert isinstance(health["uptime_seconds"], int)
            assert health["uptime_seconds"] >= 0

        with urllib.request.urlopen(f"{base}/tasks") as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert 'data-testid="task-input"' in html

        req = urllib.request.Request(
            f"{base}/api/tasks",
            data=json.dumps({"title": "沙箱验证任务"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 201
            created = json.loads(resp.read().decode("utf-8"))
            task_id = created["id"]

        toggle_req = urllib.request.Request(
            f"{base}/api/tasks/{task_id}/toggle", method="POST"
        )
        with urllib.request.urlopen(toggle_req) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8"))["status"] == "done"

        bad_req = urllib.request.Request(
            f"{base}/api/tasks",
            data=json.dumps({"title": "   "}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(bad_req)
            raise AssertionError("空标题应返回 400")
        except urllib.error.HTTPError as err:
            assert err.code == 400
    finally:
        server.shutdown()
        server.server_close()


def test_webui_delete_task_and_not_found(tmp_path: Path) -> None:
    server = create_server("127.0.0.1", 0, tmp_path / "web.db")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/tasks") as resp:
            assert resp.status == 200
            assert 'data-testid="delete-btn"' in resp.read().decode("utf-8")

        create_req = urllib.request.Request(
            f"{base}/api/tasks",
            data=json.dumps({"title": "待删除接口任务"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(create_req) as resp:
            assert resp.status == 201
            task_id = json.loads(resp.read().decode("utf-8"))["id"]

        delete_req = urllib.request.Request(
            f"{base}/api/tasks/{task_id}/delete", method="POST"
        )
        with urllib.request.urlopen(delete_req) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8"))["deleted"] is True

        with urllib.request.urlopen(f"{base}/api/tasks") as resp:
            assert json.loads(resp.read().decode("utf-8"))["total"] == 0

        missing_req = urllib.request.Request(
            f"{base}/api/tasks/{task_id}/delete", method="POST"
        )
        try:
            urllib.request.urlopen(missing_req)
            raise AssertionError("删除不存在任务应返回 404")
        except urllib.error.HTTPError as err:
            assert err.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_stats_bar_counts_and_filter(tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright

    server = create_server("127.0.0.1", 0, tmp_path / "stats.db")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/tasks")
            assert page.get_by_test_id("stats-bar").count() == 1
            page.get_by_test_id("task-input").fill("任务一")
            page.get_by_test_id("add-task-btn").click()
            page.get_by_test_id("todo-count").wait_for()
            from playwright.sync_api import expect

            expect(page.get_by_test_id("todo-count")).to_have_text("1")
            page.get_by_test_id("toggle-btn").click()
            expect(page.get_by_test_id("todo-count")).to_have_text("0")
            expect(page.get_by_test_id("done-count")).to_have_text("1")
            page.get_by_test_id("filter-status").select_option("todo")
            expect(page.get_by_test_id("task-list").locator("li")).to_have_count(0)
            expect(page.get_by_test_id("done-count")).to_have_text("1")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_empty_state(tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright

    server = create_server("127.0.0.1", 0, tmp_path / "empty.db")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/tasks")
            empty = page.get_by_test_id("empty-state")
            empty.wait_for(state="visible")
            assert "暂无任务" in empty.inner_text()
            page.get_by_test_id("task-input").fill("新任务")
            page.get_by_test_id("add-task-btn").click()
            empty.wait_for(state="hidden")
            assert "新任务" in page.get_by_test_id("task-list").inner_text()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_filter_url_refresh_and_page_reset(tmp_path: Path) -> None:
    from playwright.sync_api import expect, sync_playwright

    server = create_server("127.0.0.1", 0, tmp_path / "filter.db")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        for index in range(6):
            req = urllib.request.Request(
                f"{base}/api/tasks", data=json.dumps({"title": f"task {index}"}).encode(),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                task_id = json.load(resp)["id"]
            if index == 0:
                with urllib.request.urlopen(urllib.request.Request(
                    f"{base}/api/tasks/{task_id}/toggle", method="POST"
                )):
                    pass
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"{base}/tasks")
            page.get_by_test_id("next-page").click()
            expect(page.get_by_test_id("page-indicator")).to_contain_text("第 2 页")
            page.get_by_test_id("filter-status").select_option("done")
            expect(page).to_have_url(f"{base}/tasks?status=done")
            expect(page.get_by_test_id("page-indicator")).to_contain_text("第 1 页")
            expect(page.get_by_test_id("task-list").locator("li")).to_have_count(1)
            expect(page.get_by_test_id("task-list")).to_contain_text("task 0")
            page.reload()
            expect(page.get_by_test_id("filter-status")).to_have_value("done")
            expect(page.get_by_test_id("task-list").locator("li")).to_have_count(1)
            expect(page.get_by_test_id("task-list")).to_contain_text("task 0")
            result = page.get_by_test_id("task-list").inner_text()
            print(f"URL={page.url}; filter=done; list={result}")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_app_footer_shows_version(tmp_path: Path) -> None:
    from playwright.sync_api import expect, sync_playwright

    server = create_server("127.0.0.1", 0, tmp_path / "footer.db")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with urllib.request.urlopen(f"{base}/tasks") as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert 'data-testid="app-footer"' in html
            assert "v0.1.0" in html

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"{base}/tasks")
            footer = page.get_by_test_id("app-footer")
            expect(footer).to_be_visible()
            expect(footer).to_have_text("v0.1.0")
            pager_box = page.get_by_test_id("page-indicator").bounding_box()
            footer_box = footer.bounding_box()
            assert pager_box is not None and footer_box is not None
            assert footer_box["y"] > pager_box["y"]
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
