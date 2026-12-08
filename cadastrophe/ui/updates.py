"""Non-blocking update check and download for the installed application."""
import hashlib
import json
import logging

from PySide6.QtCore import QObject, QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QMessageBox, QProgressDialog, QPushButton

from ..core.updates import RELEASE_API, select_release
from ..i18n import tr


log = logging.getLogger(__name__)
MAX_RELEASE_BYTES = 2 * 1024**2
DOWNLOAD_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}


class Updates(QObject):
    def __init__(self, window, installed, *, network=None):
        super().__init__(window)
        self.window, self.installed = window, installed
        self.network = network if network is not None else QNetworkAccessManager(self)
        self.reply = self.offer = self.progress = None
        self.update = self.installer = self.stream = self.partial = None
        self.handoff_requested = False
        self.stopped = False
        self.manual = False
        self.notice = QPushButton(tr("Mise à jour disponible"), window)
        self.notice.setObjectName("updateNotice")
        self.notice.hide()
        self.notice.clicked.connect(self.show_offer)
        window.statusBar().addPermanentWidget(self.notice)
        self.startup = QTimer(self, singleShot=True, interval=2000)
        self.startup.timeout.connect(self.check)

    @staticmethod
    def allowed_url(url, hosts):
        return (url.isValid() and url.scheme() == "https" and url.host() in hosts
                and url.port() in (-1, 443) and not url.userInfo())

    def _get(self, url, *, download=False):
        hosts = DOWNLOAD_HOSTS if download else {"api.github.com"}
        request = QNetworkRequest(QUrl(url))
        request.setRawHeader(b"User-Agent", b"CADastrophe")
        request.setRawHeader(b"Accept", b"application/octet-stream" if download else b"application/vnd.github+json")
        request.setTransferTimeout(20000)
        request.setMaximumRedirectsAllowed(4)
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.UserVerifiedRedirectPolicy)
        reply = self.reply = self.network.get(request)
        reply.setReadBufferSize(256 * 1024)

        def redirect(target):
            if self.reply is reply:
                if self.allowed_url(reply.url().resolved(target), hosts):
                    reply.redirectAllowed.emit()
                else:
                    self._failed(tr("Redirection du téléchargement non autorisée."))

        reply.redirected.connect(redirect)
        reply.readyRead.connect(lambda: self._read(reply, download))
        reply.finished.connect(lambda: self._finished(reply, download))

    def check(self, manual=False):
        if self.stopped:
            return
        self.startup.stop()
        if self.reply is not None:
            if manual:
                self.manual = True
                if self.progress is not None:
                    self.progress.show()
                else:
                    self.window.statusBar().showMessage(tr("Recherche d’une mise à jour…"), 3000)
            return
        if self.update is not None:
            if manual:
                self.show_offer()
            return
        self.manual = manual
        if manual:
            self.window.statusBar().showMessage(tr("Recherche d’une mise à jour…"), 3000)
        self.metadata = bytearray()
        self._get(RELEASE_API)

    def _read(self, reply, download):
        if self.reply is not reply:
            return
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if status != 200:
            return
        data = bytes(reply.readAll())
        if not download:
            if len(self.metadata) + len(data) > MAX_RELEASE_BYTES:
                self._failed(tr("La réponse de GitHub est trop volumineuse."))
            else:
                self.metadata.extend(data)
            return
        if self.received + len(data) > self.update.size:
            self._failed(tr("La taille du fichier ne correspond pas à celle annoncée."))
            return
        try:
            self.stream.write(data)
        except OSError:
            self._failed(tr("Impossible d’écrire le fichier téléchargé."))
            return
        self.received += len(data)
        self.digest.update(data)
        self.progress.setValue(100 * self.received // self.update.size)

    def _finished(self, reply, download):
        if self.reply is not reply:
            return
        if (reply.error() != QNetworkReply.NetworkError.NoError
                or reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) != 200):
            log.info("Vérification/mise à jour GitHub : %s", reply.errorString())
            self._failed(tr("GitHub est inaccessible ou le téléchargement a été interrompu."))
            return
        self._read(reply, download)
        if self.reply is not reply:
            return
        self._dispose_reply()
        if download:
            try:
                self.stream.close()
                self.stream = None
                if self.received != self.update.size or self.digest.hexdigest() != self.update.sha256:
                    raise ValueError(tr("Le fichier téléchargé ne correspond pas à l’empreinte annoncée."))
                target = self.installed.handoff / self.update.filename
                self.partial.replace(target)
                self.partial = None
                self.installer = target
            except (OSError, ValueError) as exc:
                text = str(exc) if isinstance(exc, ValueError) else "Impossible de conserver l’installeur téléchargé."
                self._failed(text)
                return
            self._clear_download()
            self.notice.setText(tr("Mise à jour prête à installer"))
            self.show_offer()
            return
        try:
            self.update = select_release(json.loads(self.metadata), self.installed.version)
        except ValueError as exc:
            self._failed(str(exc) if not isinstance(exc, json.JSONDecodeError) else tr("Réponse GitHub invalide."))
            return
        if self.update is not None:
            self.notice.setText(tr('Mise à jour disponible : {0}', self.update.version))
            self.notice.show()
            if self.manual:
                self.show_offer()
        elif self.manual:
            self._inform(tr('CADastrophe {0} est à jour.', self.installed.version))

    def _inform(self, text, *, warning=False):
        if not self.stopped:
            box = QMessageBox(QMessageBox.Icon.Warning if warning else QMessageBox.Icon.Information,
                              tr("Mises à jour"), tr(text), QMessageBox.StandardButton.Ok, self.window)
            box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            box.show()

    def _dispose_reply(self):
        reply, self.reply = self.reply, None
        if reply is not None:
            if reply.isRunning():
                reply.abort()
            reply.deleteLater()

    def _clear_download(self):
        progress, self.progress = self.progress, None
        if progress is not None:
            progress.hide()
            progress.deleteLater()
        stream, self.stream = self.stream, None
        partial, self.partial = self.partial, None
        try:
            if stream is not None:
                stream.close()
        except OSError:
            log.warning("Impossible de fermer le téléchargement de mise à jour.")
        try:
            if partial is not None:
                partial.unlink(missing_ok=True)
        except OSError:
            log.warning("Le fichier de mise à jour partiel n’a pas pu être supprimé.")

    def _failed(self, message):
        notify = self.manual or self.progress is not None
        self._dispose_reply()
        self._clear_download()
        if notify:
            self._inform(message, warning=True)

    def show_offer(self):
        if self.stopped or self.update is None:
            return
        if self.progress is not None:
            self.progress.show()
            return
        if self.offer is not None:
            self.offer.raise_()
            return
        ready = self.installer is not None
        box = self.offer = QMessageBox(self.window)
        box.setWindowTitle(tr("Mise à jour de CADastrophe"))
        box.setText(tr('CADastrophe {0} est disponible.', self.update.version))
        box.setInformativeText(tr("CADastrophe vous proposera d’enregistrer vos pièces avant de se fermer.")
                               if ready else tr("Le téléchargement se fait en arrière-plan."))
        action = box.addButton(tr("Fermer et installer") if ready else tr("Télécharger"), QMessageBox.ButtonRole.AcceptRole)
        notes = box.addButton(tr("Voir les nouveautés"), QMessageBox.ButtonRole.ActionRole)
        later = box.addButton(tr("Plus tard"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(later)
        box.setEscapeButton(later)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def finish():
            clicked = box.clickedButton()
            self.offer = None
            if not self.stopped:
                if clicked is notes:
                    QDesktopServices.openUrl(QUrl(self.update.release_url))
                elif clicked is action:
                    QTimer.singleShot(0, self, self.install if ready else self.download)

        box.finished.connect(finish)
        box.show()

    def download(self):
        if self.stopped or self.reply is not None or self.update is None or self.installer is not None:
            return
        try:
            self.installed.handoff.mkdir(parents=True, exist_ok=True)
            self.partial = self.installed.handoff / "setup.part"
            self.stream = self.partial.open("xb")
        except OSError:
            self.partial = None
            self._inform(tr("Impossible de créer le fichier de téléchargement."), warning=True)
            return
        self.digest, self.received = hashlib.sha256(), 0
        self.progress = QProgressDialog(tr("Téléchargement de CADastrophe…"), tr("Annuler"), 0, 100, self.window)
        self.progress.setWindowTitle(tr("Mise à jour de CADastrophe"))
        self.progress.setAutoClose(False)
        self.progress.setAutoReset(False)
        self.progress.canceled.connect(self.cancel_download)
        self.progress.setValue(0)
        self.progress.show()
        self._get(self.update.download_url, download=True)

    def cancel_download(self):
        if self.progress is not None:
            self._dispose_reply()
            self._clear_download()

    def install(self):
        if self.stopped or self.installer is None or self.handoff_requested:
            return
        try:
            self.installed.arm(self.update)
        except OSError:
            self._inform(tr("Impossible de préparer le lancement de l’installeur."), warning=True)
            return
        self.handoff_requested = True
        if not self.window.close():
            # A normal close retains the existing save/discard/cancel workflow.
            self.handoff_requested = False
            try:
                self.installed.disarm()
            except OSError:
                self._inform(tr("Impossible de réinitialiser la demande de mise à jour."), warning=True)

    def shutdown(self):
        if self.stopped:
            return
        self.stopped = True
        self.startup.stop()
        if self.offer is not None:
            self.offer.close()
        self._dispose_reply()
        self._clear_download()
        if not self.handoff_requested:
            try:
                self.installed.disarm()
                if self.installer is not None:
                    self.installer.unlink(missing_ok=True)
                if self.installed.handoff.exists():
                    self.installed.handoff.rmdir()
            except OSError:
                log.info("Le répertoire temporaire de mise à jour n’a pas pu être supprimé.")
