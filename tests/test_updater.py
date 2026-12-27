"""在隔离目录和模拟网络中验证便携更新，包括实际的 Windows 文件替换。"""

import json
import os
import stat
import subprocess
import sys
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile, ZipInfo

import pytest
import requests

from hextech_aram import updater
from hextech_aram.config import DEFAULT_UPDATE_REPO_URL, DEFAULT_UPDATE_SOURCE, AppSettings
from hextech_aram.updater import (
    AppUpdater, ReleaseInfo, UpdateError, is_newer_version, launch_updater_script, parse_version,
    local_update_checksum, resolve_update_endpoint, stage_and_apply_portable_update,
    verify_local_update_zip,
)

MANIFEST = "https://example.org/update-manifest.json"
URL = "https://example.org/portable.zip"
EXE = "HextechAramHelper.exe"
GITHUB = "https://api.github.com/repos/name/repo/releases/latest"
JSDELIVR = "https://cdn.jsdelivr.net/gh/name/repo@main/update-manifest.json"
FASTLY = "https://fastly.jsdelivr.net/gh/name/repo@main/update-manifest.json"
RAW = "https://raw.githubusercontent.com/name/repo/main/update-manifest.json"
ASSET = "https://github.com/name/repo/releases/download/v0.4.0/portable-win64.zip"
PROXY = f"https://gh-proxy.com/{ASSET}"
GHFAST = f"https://ghfast.top/{ASSET}"


def test_default_update_source_and_explicit_opt_out(tmp_path):
    path = tmp_path / "settings.json"
    assert DEFAULT_UPDATE_SOURCE == "88fcfnkh8c-star/hextech-aram-helper"
    assert DEFAULT_UPDATE_REPO_URL == "https://github.com/" + DEFAULT_UPDATE_SOURCE
    assert AppSettings().update_source == AppSettings.load(path).update_source == DEFAULT_UPDATE_SOURCE
    path.write_text('{"band": "high"}', encoding="utf-8")
    settings = AppSettings.load(path)
    assert settings.update_source == DEFAULT_UPDATE_SOURCE and settings.band == "high"
    assert settings.auto_check_app_update and settings.app_update_check_minutes == 30
    settings.update_source = ""
    settings.save(path)
    assert AppSettings.load(path).update_source == ""


@pytest.mark.parametrize("minutes, expected", [
    (5, 5), (1440, 1440), (4, 30), (1441, 30), (True, 30), ("60", 30), (10.5, 30),
])
def test_update_check_interval(tmp_path, minutes, expected):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"app_update_check_minutes": minutes}), encoding="utf-8")
    assert AppSettings.load(path).app_update_check_minutes == expected


class Server:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, *, stream, timeout, headers, allow_redirects):
        assert stream and timeout > 0 and not allow_redirects
        self.calls.append(url)
        body = self.routes[url]
        if isinstance(body, Exception):
            raise body
        response = requests.Response()
        if isinstance(body, tuple):
            response.status_code, response.headers["Location"] = body
            body = b""
        else:
            response.status_code = 200
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        response.raw = BytesIO(data)
        return response


def archive(files):
    stream = BytesIO()
    with ZipFile(stream, "w") as pack:
        for name, content in files.items():
            pack.writestr(name, content)
    return stream.getvalue()


def release(data: bytes):
    return ReleaseInfo("0.3.0", download_url=URL, sha256=sha256(data).hexdigest(), size_bytes=len(data))


@pytest.mark.parametrize("remote,current,expected", [
    ("v0.2.1", "0.2.0", True), ("0.10.0", "0.2.9", True), ("v0.2", "0.2.0", False),
    ("0.2.1-alpha", "0.2.0", True), ("0.2.1-beta", "0.2.1", False),
    ("0.2.1", "0.2.1-rc.1", True), ("1.0.0-rc.10", "1.0.0-rc.2", True),
    ("1.1rc1", "1.1rc2", False), ("1.1.0+2", "1.1.0+1", False), ("未知", "1.0", False),
])
def test_version_order(remote, current, expected):
    assert parse_version("v0.10.1-beta.2+build") == (0, 10, 1)
    assert is_newer_version(remote, current) is expected


@pytest.mark.parametrize("source", [
    "", "file:///C:/更新包.zip", "javascript://test", "http://localhost.invalid",
    "http://example.org", "http://localhost@example.org", "https://bad:99999",
    "https://bad\\@example.org", "https:///example.org", "gitee:owner/../repo",
])
def test_reject_untrusted_endpoints(source):
    with pytest.raises(UpdateError):
        resolve_update_endpoint(source)


@pytest.mark.parametrize("kind,source,endpoint", [
    ("github", "name/repo", "https://api.github.com/repos/name/repo/releases/latest"),
    ("gitee", "gitee:name/repo", "https://gitee.com/api/v5/repos/name/repo/releases/latest"),
])
def test_release_api_and_hash_selection(kind, source, endpoint):
    assert resolve_update_endpoint(source) == resolve_update_endpoint(endpoint) == (kind, endpoint)
    digest = sha256(b"zip").hexdigest()
    name = "hextech-win64-v0.4.0.zip"
    doc = {
        "tag_name": "v0.4.0", "name": "稳定版", "body": f"更新说明\nSHA-256: {digest}",
        "html_url": "https://example.org/changelog", "published_at": "2026-10-10T10:10:10Z",
        "assets": [
            {"name": "hextech-linux.zip", "browser_download_url": "https://example.org/linux"},
            {"name": "docs.zip", "browser_download_url": "https://example.org/docs"},
            {"name": name, "browser_download_url" if kind == "github" else "url": URL, "size": 314},
        ],
    }
    if kind == "github":
        doc["body"] = "更新说明"
        doc["assets"].append({"name": name + ".sha256", "browser_download_url": URL + ".sha256"})
    server = Server({endpoint: doc, URL + ".sha256": f"{digest.upper()}  {name}\n".encode()})
    service = AppUpdater(session=server)
    assert service.check_for_update(source, "0.3.1") == ReleaseInfo(
        "0.4.0", "稳定版", doc["body"], URL, digest, 314,
        doc["html_url"], kind, doc["published_at"],
    )
    assert (URL + ".sha256" in server.calls) == (kind == "github")
    server.calls.clear()
    assert service.check_for_update(endpoint, "0.4.0") is None
    assert server.calls == [endpoint]
    assert service.check_for_update(endpoint) is None


def test_manifest_and_optional_sha():
    doc = {"version": "v0.4.0", "notes": "优化体验", "download_url": URL, "size_bytes": 54,
           "html_url": "https://example.org/1", "sha256": "A" * 64}
    service = AppUpdater(session=Server({MANIFEST: doc}))
    assert service.check_for_update(MANIFEST, "0.3.1") == ReleaseInfo(
        "0.4.0", "v0.4.0", "优化体验", URL, "a" * 64, 54, doc["html_url"],
    )
    doc["sha256"] = "错"
    with pytest.raises(UpdateError, match="SHA-256"):
        service.check_for_update(MANIFEST, "0.3.1")
    del doc["sha256"]
    assert service.check_for_update(MANIFEST, "0.3.1").sha256 == ""
    for key in ("download_url", "html_url"):
        with pytest.raises(UpdateError, match="地址"):
            AppUpdater(Server({MANIFEST: {**doc, key: "file:///x"}})).check_for_update(MANIFEST, "0.3.1")


@pytest.mark.parametrize("source,prior,success", [
    ("name/repo", {GITHUB: requests.Timeout()}, JSDELIVR),
    (GITHUB, {GITHUB: (403, ""), JSDELIVR: requests.ConnectionError()}, FASTLY),
    ("name/repo", {GITHUB: (404, ""), JSDELIVR: {"version": "0.2"}, FASTLY: (503, "")}, RAW),
])
def test_github_release_manifest_fallback(source, prior, success):
    manifest = {"version": "v0.4.0", "download_url": ASSET, "sha256": "A" * 64, "notes": "改进更新"}
    server = Server({**prior, success: manifest})
    info = AppUpdater(server).check_for_update(source, "0.3.1")
    assert info == ReleaseInfo("0.4.0", "v0.4.0", "改进更新", ASSET, "a" * 64)
    assert server.calls == [*prior, success]


def test_github_unreachable_or_no_newer_release():
    server = Server({url: requests.Timeout() for url in (GITHUB, JSDELIVR, FASTLY, RAW)})
    service = AppUpdater(server)
    with pytest.raises(UpdateError):
        service.check_for_update(GITHUB)
    assert server.calls == [GITHUB, JSDELIVR, FASTLY, RAW]
    server.routes[FASTLY] = {"version": "v0.3.1"}
    assert service.check_for_update(GITHUB, "0.3.1") is None


def test_github_asset_digest_avoids_blocked_sidecar():
    server = Server({GITHUB: {"tag_name": "v0.4.0", "assets": [
        {"name": "win64.zip", "browser_download_url": ASSET, "digest": "sha256:" + "a" * 64},
        {"name": "win64.zip.sha256", "browser_download_url": ASSET + ".sha256"},
    ]}})
    assert AppUpdater(server).check_for_update("name/repo", "0.3.1").sha256 == "a" * 64
    assert server.calls == [GITHUB]


@pytest.mark.parametrize("version", ["1.1.4", "1.1.4-rc.2", "1.1.4+build.2"])
def test_release_selects_only_exact_version_and_its_own_checksum(version):
    assets = [
        {"name": f"HextechAramHelper-v{old}-win64.zip", "url": URL + "/old"}
        for old in ("1.1.3", "1.1.40", "1.1.4-rc.1", "1.1.4+build.1")
    ]
    assets.extend([{"name": "hextech-win64-v1.1.2.zip", "url": URL + "/old"},
                   {"name": "hextech-aram-helper.zip", "url": URL + "/source"}])
    doc = {"tag_name": "v" + version, "assets": assets}
    server = Server({GITHUB: doc, URL + ".sha256": b"a" * 64})
    service = AppUpdater(server)
    with pytest.raises(UpdateError, match="Windows"):
        service.check_for_update(GITHUB, "1.1.3")
    name = f"HextechAramHelper-v{version}-win64.zip"
    assets.extend([{"name": name, "url": URL}, {"name": name + ".sha256", "url": URL + ".sha256"}])
    result = service.check_for_update(GITHUB, "1.1.3")
    assert result.download_url == URL and result.sha256 == "a" * 64
    assert server.calls == [GITHUB, GITHUB, URL + ".sha256"]


@pytest.mark.parametrize("name", [
    "HextechAramHelper-v1.1.4-win64.zip",
    "HextechAramHelper-v1.1.4-windows-x86_64.zip",
    "HextechAramHelper-windows-x86_64-v1.1.4.zip",
    "HextechAramHelper_windows_x86_64_1.1.4_portable.zip",
])
def test_release_prefers_exact_version_over_higher_scoring_generic_zip(name):
    generic = {"name": "portable-win64.zip", "url": URL, "digest": "sha256:" + "a" * 64}
    exact = {"name": name, "url": URL + "/exact", "digest": "sha256:" + "b" * 64}
    assets = [generic, {"name": name.replace("1.1.4", "1.1.3"), "url": URL + "/old"}]
    service = AppUpdater(Server({GITHUB: {"tag_name": "v1.1.4", "assets": assets}}))
    assert service.check_for_update(GITHUB, "1.1.3").download_url == URL
    assets.append(exact)
    release = service.check_for_update(GITHUB, "1.1.3")
    assert (release.download_url, release.sha256) == (exact["url"], "b" * 64)


def test_release_treats_x86_64_without_version_as_generic_zip():
    asset = {"name": "HextechAramHelper-windows-x86_64.zip", "url": URL}
    service = AppUpdater(Server({GITHUB: {"tag_name": "v1.1.4", "assets": [asset]}}))
    assert service.check_for_update(GITHUB, "1.1.3").download_url == URL


@pytest.mark.parametrize("names", [
    ("first-win64.zip", "second-win64.zip"),
    ("portable-v1.1.4-win64.zip", "portable-win64-v1.1.4.zip"),
    ("win64.zip", "win64.zip"),
])
def test_release_rejects_ambiguous_best_windows_assets(names):
    assets = [{"name": name, "url": URL + str(index)} for index, name in enumerate(names)]
    server = Server({GITHUB: {"tag_name": "v1.1.4", "assets": {"links": assets}}})
    with pytest.raises(UpdateError, match="多个"):
        AppUpdater(server).check_for_update(GITHUB, "1.1.3")
    assert server.calls == [GITHUB]


def test_redirect_checked_before_request():
    server = Server({MANIFEST: (301, "http://example.org/update.json")})
    with pytest.raises(UpdateError, match="重定向"):
        AppUpdater(server).check_for_update(MANIFEST)
    assert server.calls == [MANIFEST]
    with pytest.raises(UpdateError):
        AppUpdater(Server({MANIFEST: requests.Timeout()})).check_for_update(MANIFEST)


def test_reject_oversized_release_before_display():
    doc = {"version": "9.9.9", "download_url": URL, "size_bytes": 10 ** 400}
    with pytest.raises(UpdateError, match="体积"):
        AppUpdater(Server({MANIFEST: doc})).check_for_update(MANIFEST, "0.2.0")


def test_stream_sha256_and_atomic_download(tmp_path, portable_files):
    data = archive({EXE: b"program", **portable_files})
    server = Server({URL: data})
    events = []
    service = AppUpdater(server)
    path = service.download_update(release(data), tmp_path, lambda *args: events.append(args))
    assert path.read_bytes() == data
    assert events[-1][:2] == (len(data), len(data))
    server.routes[URL] = data + b"!"
    with pytest.raises(UpdateError, match="SHA-256"):
        service.download_update(release(data), tmp_path)
    assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == data


def test_github_download_restarts_after_interrupted_stream(tmp_path, monkeypatch, portable_files):
    data = archive({EXE: b"program", **portable_files})
    info = ReleaseInfo("0.4.0", download_url=ASSET, sha256=sha256(data).hexdigest().upper())
    server = Server({ASSET: b"partial", PROXY: requests.Timeout(), GHFAST: data})
    original = requests.Response.iter_content

    def interrupted(response, size):
        for chunk in original(response, size):
            yield chunk
            if chunk == b"partial":
                raise requests.ConnectionError()

    monkeypatch.setattr(requests.Response, "iter_content", interrupted)
    result = AppUpdater(server).download_update(info, tmp_path)
    assert server.calls == [ASSET, PROXY, GHFAST]
    assert result.read_bytes() == data and list(tmp_path.iterdir()) == [result]


def test_github_proxy_requires_hash_and_never_retries_bad_payloads(tmp_path):
    data = archive({EXE: b"program"})
    server = Server({ASSET: requests.Timeout(), PROXY: data})
    service = AppUpdater(server)
    with pytest.raises(UpdateError):
        service.download_update(ReleaseInfo("0.4.0", download_url=ASSET), tmp_path)
    assert server.calls == [ASSET]
    server.calls.clear()
    with pytest.raises(UpdateError, match="SHA-256"):
        service.download_update(ReleaseInfo("0.4.0", download_url=ASSET, sha256="错"), tmp_path)
    assert not server.calls
    with pytest.raises(UpdateError, match="SHA-256"):
        service.download_update(ReleaseInfo("0.4.0", download_url=ASSET, sha256="0" * 64), tmp_path)
    assert server.calls == [ASSET, PROXY]
    server.calls.clear()
    bad = archive({EXE: b"x", "../file": b"x"})
    server.routes[PROXY] = bad
    with pytest.raises(UpdateError, match="路径"):
        service.download_update(ReleaseInfo("0.4.0", download_url=ASSET,
                                            sha256=sha256(bad).hexdigest()), tmp_path)
    assert server.calls == [ASSET, PROXY]
    assert not list(tmp_path.iterdir())


def test_github_direct_unverified_response_is_not_installed_or_proxied(tmp_path):
    server = Server({ASSET: archive({EXE: b"program"})})
    for digest in ("", "0" * 64):
        server.calls.clear()
        with pytest.raises(UpdateError, match="SHA-256"):
            AppUpdater(server).download_update(ReleaseInfo("0.4.0", download_url=ASSET,
                                                          sha256=digest), tmp_path)
        assert server.calls == [ASSET]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("url", [
    URL, ASSET + "?token=private", ASSET.replace("github.com", "github.com.test"),
])
def test_never_proxy_other_hosts_or_private_links(tmp_path, url):
    server = Server({url: requests.Timeout()})
    with pytest.raises(UpdateError):
        AppUpdater(server).download_update(ReleaseInfo("0.4", download_url=url, sha256="a" * 64), tmp_path)
    assert server.calls == [url]


def test_cancel_and_limit_even_without_content_length(tmp_path, monkeypatch):
    data = archive({EXE: b"x" * 300000})
    service = AppUpdater(Server({URL: data}))
    stop = Event()
    with pytest.raises(UpdateError, match="取消"):
        service.download_update(release(data), tmp_path, lambda *args: stop.set(), stop)
    monkeypatch.setattr(updater, "MAX_DOWNLOAD_BYTES", 1024)
    with pytest.raises(UpdateError, match="体积"):
        service.download_update(ReleaseInfo("0.4", download_url=URL), tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name", [
    "../outside", "dir/../../outside", "dir\\..\\outside", "/abs", "//host/path", "C:/abs",
    "C:relative", "settings.json:ads", "logs./file", "DATA /personal.db", "SETTIN~1.JSO",
    "data/aux.txt", "data//folder",
])
def test_zip_slip_and_windows_aliases(tmp_path, name):
    data = archive({EXE: b"program", name: b"escape"})
    with pytest.raises(UpdateError, match="路径"):
        AppUpdater(Server({URL: data})).download_update(release(data), tmp_path)
    assert not list(tmp_path.iterdir())


def test_reject_links_duplicates_crc_and_bad_zip(tmp_path):
    link = ZipInfo("assets")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    for data in (archive({link: b"../settings.json"}), archive({EXE: b"x", EXE.upper(): b"x"}),
                 archive({"dir": b"file", "DIR/sub": b"conflict"}),
                 archive({EXE: b"some text"}).replace(b"some text", b"corrupted"), b"not zip"):
        with pytest.raises(UpdateError):
            AppUpdater(Server({URL: data})).download_update(release(data), tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("suffix", [".zip.sha256", ".sha256"])
def test_local_portable_sha256_verified_again_before_install(tmp_path, monkeypatch, suffix, portable_files):
    path = tmp_path / "本地更新.zip"
    files = {EXE: b"program", **portable_files}
    data = archive({"HextechAramHelper/" + name: content for name, content in files.items()})
    path.write_bytes(data)
    assert local_update_checksum(path) == ""
    assert verify_local_update_zip(path) == path
    sidecar = path.with_suffix(suffix)
    sidecar.write_text(f"{sha256(data).hexdigest().upper()}  {path.name}\n", encoding="utf-8-sig")
    assert local_update_checksum(path) == sha256(data).hexdigest()
    assert AppUpdater().verify_local_update_zip(path) == path
    path.write_bytes(archive({EXE: b"changed"}))
    with pytest.raises(UpdateError, match="SHA-256"):
        verify_local_update_zip(path)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with pytest.raises(UpdateError, match="SHA-256"):
        stage_and_apply_portable_update(path, tmp_path / "app", 1)
    sidecar.write_text("内容错误", encoding="utf-8")
    with pytest.raises(UpdateError, match="SHA-256"):
        verify_local_update_zip(path)


def test_local_sha256_is_pinned_even_if_sidecar_changes_or_disappears(tmp_path, monkeypatch,
                                                                    portable_files):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    path = tmp_path / "本地更新.zip"
    data = archive({EXE: b"program", **portable_files})
    path.write_bytes(data)
    sidecar = path.with_suffix(".zip.sha256")
    sidecar.write_text(sha256(data).hexdigest(), encoding="ascii")
    expected = local_update_checksum(path)
    sidecar.write_text("0" * 64, encoding="ascii")
    with pytest.raises(UpdateError, match="SHA-256"):
        stage_and_apply_portable_update(path, tmp_path, 1, expected_sha256=expected)
    sidecar.unlink()
    path.write_bytes(archive({EXE: b"changed", **portable_files}))
    with pytest.raises(UpdateError, match="SHA-256"):
        stage_and_apply_portable_update(path, tmp_path, 1, expected_sha256=expected)
    assert not list((tmp_path / "data/updates").iterdir())


def test_local_checksum_rejects_invalid_or_inconsistent_files(tmp_path):
    path = tmp_path / "本地更新.zip"
    path.with_suffix(".zip.sha256").write_text("0" * 64, encoding="ascii")
    for invalid in (b"\xff", b"", b"1" * 64, b"A" * 16385):
        path.with_suffix(".sha256").write_bytes(invalid)
        with pytest.raises(UpdateError, match="SHA-256"):
            local_update_checksum(path)


def test_local_zip_checks_portable_layout_paths_and_crc(tmp_path, portable_files):
    path = tmp_path / "update.zip"
    data = archive({EXE: b"program", **portable_files})
    path.write_bytes(data)
    assert verify_local_update_zip(path) == path
    for data in (archive({"other.exe": b"x"}), archive({EXE: b""}),
                 archive({EXE: b"program"}), archive({EXE: b"program", "_internal/": b""}),
                 archive({EXE: b"p", "../settings.json": b"escape"}),
                 data.replace(b"program", b"damaged"), b"broken"):
        path.write_bytes(data)
        with pytest.raises(UpdateError):
            verify_local_update_zip(path)
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("member", [
    "_internal/python315.dll", "_internal/base_library.zip", "_internal/PySide6/Qt6Core.dll",
    "_internal/PySide6/Qt6Network.dll", "_internal/PySide6/QtNetwork.pyd",
    "_internal/PySide6/plugins/platforms/qwindows.dll", "_internal/assets/hextech_icon.ico",
    "_internal/data/fallback/meta.json", "_internal/data/fallback/heroes.json",
    "_internal/data/fallback/augments.json",
])
def test_reject_incomplete_or_empty_runtime_files_before_install(tmp_path, monkeypatch,
                                                               portable_files, member):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    path = tmp_path / "update.zip"
    files = {EXE: b"program", **portable_files}
    del files[member]
    for entries in (files, {**files, member: b""}):
        data = archive(entries)
        path.write_bytes(data)
        path.with_suffix(".sha256").write_text(sha256(data).hexdigest(), encoding="ascii")
        with pytest.raises(UpdateError, match="结构不完整"):
            verify_local_update_zip(path)
        with pytest.raises(UpdateError, match="结构不完整"):
            stage_and_apply_portable_update(path, tmp_path, 1)
    assert not list((tmp_path / "data/updates").iterdir())


def test_source_mode_and_recheck_before_stage(tmp_path, monkeypatch):
    app = tmp_path / "app"
    path = tmp_path / "update.zip"
    path.write_bytes(archive({EXE: b"exe"}))
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert stage_and_apply_portable_update(path, app, 1) == path
    with pytest.raises(UpdateError):
        launch_updater_script(path)
    assert not app.exists()
    monkeypatch.setattr(sys, "frozen", True)
    with pytest.raises(UpdateError, match="SHA-256"):
        stage_and_apply_portable_update(path, app, 1, expected_sha256="c" * 64)
    path.write_bytes(archive({"other.exe": b"exe"}))
    with pytest.raises(UpdateError, match="缺少主程序"):
        stage_and_apply_portable_update(path, app, 1)
    path.write_bytes(archive({EXE: b"exe", "../outside": b"!"}))
    with pytest.raises(UpdateError, match="路径"):
        stage_and_apply_portable_update(path, app, 1)
    assert not list((app / "data/updates").iterdir())


def test_detached_updater_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    script = tmp_path / "含空格 的目录" / "apply_update.ps1"
    script.parent.mkdir()
    ready = script.with_name("ready.ok")
    process = Mock()
    process.poll.return_value = None
    started = Mock(return_value=process)
    monkeypatch.setattr(subprocess, "Popen", started)
    clock = SimpleNamespace(monotonic=Mock(side_effect=[0, .05, 3]), sleep=lambda _: ready.touch())
    monkeypatch.setattr(updater, "time", clock)
    launch_updater_script(script)
    assert ready.is_file() and process.poll.call_count == 2
    args, options = started.call_args.args[0], started.call_args.kwargs
    assert args[-2:] == ["-File", script]
    assert options["creationflags"] == subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
    assert options["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    with pytest.raises(UpdateError, match="已存在"):
        launch_updater_script(script)
    started.assert_called_once()


def run_script(script):
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", script], timeout=30, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )


@pytest.fixture(scope="module")
def update_executables(tmp_path_factory):
    """用 Windows 自带 .NET Framework 编译两个短命进程，实际执行新版和回滚启动。"""
    folder = tmp_path_factory.mktemp("health")
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"

    def compile_app(name, code):
        source = folder / (name + ".cs")
        source.write_text(
            "using System; using System.IO; using System.Threading;\n"
            "class Program { static int Main(string[] args) {\n" + code + "\n} }", encoding="ascii")
        subprocess.run([csc, "/nologo", source], cwd=folder, check=True, capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)
        return (folder / (name + ".exe")).read_bytes()

    old = compile_app("Previous", """
        if (args.Length != 0) return 1;
        File.WriteAllText("restarted.txt", "OK");
        return 0;
    """)
    new = compile_app("Candidate", """
        if (args.Length != 2 || args[0] != "--health-check-file") return 1;
        string backup = Path.Combine(Path.GetDirectoryName(args[1]), "backup", "HextechAramHelper.exe");
        if (!File.Exists(backup)) return 2;
        if (File.Exists("crash")) return 3;
        if (File.Exists("no-marker")) return 0;
        if (File.Exists("hang")) {
            File.WriteAllText(args[1], "NOT OK");
            Thread.Sleep(30000);
            return 4;
        }
        File.WriteAllText(args[1], "OK");
        Thread.Sleep(750);
        return 0;
    """)
    return old, new


def test_powershell_replaces_and_restarts_without_touching_user_files(
        tmp_path, monkeypatch, portable_files, update_executables):
    app = tmp_path / "便携版 [测试] ' A"
    protected = ["settings.json", "data/personal.db", "data/personal.db-wal", "data/personal.db-shm",
                 "data/cache/a/b.json", "data/icons/a.png", "data/updates/existing.zip", "logs/app.log"]
    for name in protected + [EXE, "_internal/old.dll"]:
        target = app / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"keep")
    previous, executable = update_executables
    (app / EXE).write_bytes(previous)
    package = tmp_path / "update.zip"
    files = {EXE: executable, **portable_files, "_internal/old.dll": b"new", "data/fallback/new.json": b"{}",
             **{name.upper(): b"overwrite" for name in protected}}
    package.write_bytes(archive({"HextechAramHelper/" + k: v for k, v in files.items()}))
    process = subprocess.Popen([sys.executable, "-c", "pass"], creationflags=subprocess.CREATE_NO_WINDOW)
    assert process.wait(timeout=10) == 0
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    script = AppUpdater().stage_and_apply_portable_update(
        package, app, process.pid, expected_sha256=sha256(package.read_bytes()).hexdigest(),
    )
    assert script.name == "apply_update.ps1" and script.is_relative_to(app / "data/updates")
    result = run_script(script)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert (script.parent / "ready.ok").is_file()
    assert (app / EXE).read_bytes() == executable and (app / "_internal/old.dll").read_bytes() == b"new"
    assert (app / "data/fallback/new.json").read_bytes() == b"{}"
    assert all((app / name).read_bytes() == b"keep" for name in protected)
    assert not (script.parent / "stage").exists()
    assert not (script.parent / "backup").exists()
    assert not (script.parent / "health.ok").exists()
    assert not (app / "restarted.txt").exists()
    assert "健康检查通过" in (script.parent / "update.log").read_text(encoding="utf-8")


def test_powershell_rolls_back_after_copy_conflict(tmp_path, monkeypatch, portable_files,
                                                   update_executables):
    app = tmp_path / "app"
    (app / "z.txt").mkdir(parents=True)
    (app / EXE).write_bytes(update_executables[0])
    package = tmp_path / "new.zip"
    package.write_bytes(archive({EXE: b"new", "z.txt": b"conflict", **portable_files}))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    script = stage_and_apply_portable_update(package, app, 2147483647)
    assert run_script(script).returncode != 0
    assert (app / EXE).read_bytes() == update_executables[0] and (app / "z.txt").is_dir()
    assert (script.parent / "error.txt").is_file()
    assert not (app / "_internal").exists()
    assert "已重启旧版" in (script.parent / "update.log").read_text(encoding="utf-8")


def test_powershell_rejects_stale_health_marker(tmp_path, monkeypatch, portable_files):
    app = tmp_path / "app"
    app.mkdir()
    (app / EXE).write_bytes(b"previous")
    package = tmp_path / "new.zip"
    package.write_bytes(archive({EXE: b"new", **portable_files}))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    script = stage_and_apply_portable_update(package, app, 2147483647)
    (script.parent / "health.ok").write_bytes(b"OK")
    assert run_script(script).returncode != 0
    assert not (script.parent / "ready.ok").exists()
    assert (app / EXE).read_bytes() == b"previous"
    assert "拒绝复用" in (script.parent / "update.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("case", ["invalid-exe", "crash", "no-marker", "hang"])
def test_health_failure_restores_all_files_retains_backup_and_restarts_old(
        tmp_path, monkeypatch, portable_files, update_executables, case):
    app = tmp_path / "回滚 [A] ' 测试"
    old, new = update_executables
    (app / "_internal").mkdir(parents=True)
    (app / EXE).write_bytes(old)
    (app / "_internal/base_library.zip").write_bytes(b"previous")
    (app / case).touch()
    package = tmp_path / "new.zip"
    package.write_bytes(archive({EXE: b"invalid" if case == "invalid-exe" else new,
                                 **portable_files, "new/file.txt": b"new"}))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    script = stage_and_apply_portable_update(package, app, 2147483647)
    start = monotonic()
    result = run_script(script)
    assert result.returncode != 0
    work = script.parent
    log = (work / "update.log").read_text(encoding="utf-8")
    assert "更新失败" in log and "已重启旧版" in log
    if case == "hang":
        assert monotonic() - start >= 15 and "健康检查超时" in log
    if case in ("crash", "no-marker"):
        assert "新版启动后退出" in log
    deadline = monotonic() + 5
    while not (app / "restarted.txt").exists() and monotonic() < deadline:
        sleep(.02)
    assert (app / "restarted.txt").read_bytes() == b"OK"
    assert (app / EXE).read_bytes() == (work / "backup" / EXE).read_bytes() == old
    assert (work / "backup/_internal/base_library.zip").read_bytes() == b"previous"
    assert (app / "_internal/base_library.zip").read_bytes() == b"previous"
    assert not (app / "new").exists() and not (work / "stage").exists()
    assert list((app / "_internal").iterdir()) == [app / "_internal/base_library.zip"]
