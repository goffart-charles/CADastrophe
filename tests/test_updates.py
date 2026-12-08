"""Update validation, native Qt transfer lifecycle and document close guard."""
import hashlib
import json

import pytest
from PySide6.QtCore import QIODevice, QUrl
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

from cadastrophe.core.updates import InstalledRelease, RELEASE_API, REPOSITORY, select_release
from cadastrophe.ui.updates import DOWNLOAD_HOSTS, Updates


PAYLOAD = b"test installer content"


def release(version="0.2.10"):
    name = f"CADastrophe-{version}-windows-x64-setup.exe"
    asset = dict(name=name, state="uploaded", size=len(PAYLOAD),
                 digest="sha256:"+hashlib.sha256(PAYLOAD).hexdigest(),
                 browser_download_url=f"https://github.com/{REPOSITORY}/releases/download/v{version}/{name}")
    return dict(tag_name="v"+version, draft=False, prerelease=False, assets=[asset])


def test_updates_select_stable_asset_and_compare_versions_numerically(tmp_path):
    assert not select_release(release("0.2.4"), "0.2.4")
    assert not select_release(release("0.2.4"), "0.2.10")
    update = select_release(release(), "0.2.9")
    assert update.version == "0.2.10"
    assert update.release_url == f"https://github.com/{REPOSITORY}/releases/tag/v0.2.10"
    (tmp_path / "release.json").write_text('{"version":"0.2.4"}', encoding="utf-8")
    assert InstalledRelease.discover(tmp_path, None) is None
    assert InstalledRelease.discover(tmp_path, "relative") is None
    assert InstalledRelease.discover(tmp_path, tmp_path / "handoff").version == "0.2.4"


@pytest.mark.parametrize("change", [
    lambda data: data.update(draft=True),
    lambda data: data.update(prerelease=True),
    lambda data: data.update(tag_name="v0.3.0-rc.1"),
    lambda data: data["assets"].append(data["assets"][0]),
    lambda data: data["assets"][0].update(digest=None),
    lambda data: data["assets"][0].update(size=True),
    lambda data: data["assets"][0].update(state="starter"),
    lambda data: data["assets"][0].update(browser_download_url="https://github.com/other/setup.exe"),
])
def test_updates_refuse_unverifiable_releases(change):
    data = release()
    change(data)
    with pytest.raises(ValueError):
        select_release(data, "0.2.4")


class Reply(QNetworkReply):
    def __init__(self, request):
        super().__init__()
        self.setUrl(request.url())
        self.open(QIODevice.OpenModeFlag.ReadOnly | QIODevice.OpenModeFlag.Unbuffered)
        self.buffer = bytearray()
        self.aborted = False

    def abort(self):
        self.aborted = True
        self.setFinished(True)
        self.finished.emit()

    def bytesAvailable(self):
        return len(self.buffer) + super().bytesAvailable()

    def readData(self, maximum):
        data = bytes(self.buffer[:maximum])
        del self.buffer[:maximum]
        return data

    def deliver(self, data, *, done=True, status=200):
        self.setAttribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute, status)
        self.buffer.extend(data)
        self.readyRead.emit()
        if done and not self.aborted:
            self.setFinished(True)
            self.finished.emit()


class Network:
    def get(self, request):
        assert request.transferTimeout() == 20000
        assert not request.hasRawHeader("Authorization")
        self.current = Reply(request)
        return self.current


@pytest.fixture
def updates(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    # No real GitHub request, browser or installation is triggered by tests.
    network = Network()
    controller = Updates(window, InstalledRelease("0.2.4", tmp_path / "package"), network=network)
    try:
        yield controller, network
    finally:
        controller.shutdown()
        window.close()
        window.deleteLater()
        app.processEvents()


def find_update(controller, network):
    controller.check()
    assert network.current.url().toString() == RELEASE_API
    network.current.deliver(json.dumps(release()).encode())
    assert not controller.notice.isHidden()
    assert controller.offer is None and controller.installer is None
    assert not controller.installed.handoff.exists()


def test_updates_download_only_on_request_and_remove_payload_on_normal_exit(updates):
    controller, network = updates
    find_update(controller, network)
    controller.show_offer()
    next(button for button in controller.offer.buttons() if button.text() == "Plus tard").click()
    assert controller.reply is None
    controller.show_offer()
    next(button for button in controller.offer.buttons() if button.text() == "Télécharger").click()
    QApplication.processEvents()
    assert network.current.url().toString() == controller.update.download_url
    network.current.deliver(PAYLOAD[:7], done=False)
    assert controller.progress.value() == 100 * 7 // len(PAYLOAD)
    network.current.deliver(PAYLOAD[7:])
    assert controller.installer.read_bytes() == PAYLOAD
    assert not (controller.installed.handoff / "install.txt").exists()
    assert controller.progress is None and controller.offer is not None
    controller.shutdown()
    assert not controller.installed.handoff.exists()


@pytest.mark.parametrize("how", ["cancel", "invalid_hash", "too_large", "redirect"])
def test_updates_discard_partial_or_untrusted_file(updates, how):
    controller, network = updates
    find_update(controller, network)
    controller.download()
    reply = network.current
    if how == "cancel":
        reply.deliver(PAYLOAD[:7], done=False)
        controller.cancel_download()
        assert reply.aborted
    elif how == "redirect":
        reply.redirected.emit(QUrl("https://example.org/setup.exe"))
        assert reply.aborted
    else:
        reply.deliver(b"!" * (len(PAYLOAD) + (how == "too_large")))
    assert not list(controller.installed.handoff.iterdir())
    assert controller.reply is None and controller.progress is None and controller.installer is None


def test_updates_startup_network_errors_do_not_show_a_dialog(updates):
    controller, network = updates
    controller.check()
    network.current.deliver(b"", status=503)
    assert not controller.window.findChildren(QMessageBox) and not controller.notice.isVisible()
    assert not Updates.allowed_url(QUrl("http://github.com/setup.exe"), DOWNLOAD_HOSTS)
    assert not Updates.allowed_url(QUrl("https://github.com.invalid/setup.exe"), DOWNLOAD_HOSTS)
    assert Updates.allowed_url(QUrl("https://release-assets.githubusercontent.com/setup.exe?ticket=123"), DOWNLOAD_HOSTS)


def test_updates_cancel_close_then_keep_installer_only_after_confirmed_close(tmp_path, monkeypatch):
    from cadastrophe.app import MainWindow
    from cadastrophe.document import SceneObject
    from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox

    app = QApplication.instance() or QApplication([])
    installed = InstalledRelease("0.2.4", tmp_path / "payload")
    window = MainWindow(installed_release=installed, preferences_path=tmp_path / "preferences.json")
    controller = window.updates
    network = controller.network = Network()
    doc = window.documents.active_document
    doc.add(SceneObject("Modifié", BRepPrimAPI_MakeBox(1, 1, 1).Shape(), (.7, .7, .7)))
    assert doc.is_modified
    try:
        assert window.command_registry.execute("help.check_updates")
        network.current.deliver(json.dumps(release()).encode())
        controller.offer.close()
        controller.download()
        network.current.deliver(PAYLOAD)
        controller.offer.close()
        monkeypatch.setattr(window, "confirm_discard", lambda document: False)
        controller.install()
        assert window.documents.active_document is doc and not window._closing
        assert controller.installer.is_file() and not controller.handoff_requested
        assert not (installed.handoff / "install.txt").exists()
        monkeypatch.setattr(window, "confirm_discard", lambda document: True)
        controller.install()
        assert window._closing and controller.handoff_requested
        assert (installed.handoff / "install.txt").read_text().splitlines() == [
            controller.update.filename, controller.update.sha256]
        assert controller.installer.is_file()
    finally:
        monkeypatch.setattr(window, "confirm_discard", lambda document: True)
        window.close()
        window.deleteLater()
        app.processEvents()
