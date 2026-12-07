"""
FileShare - envio de arquivos direto pro servidor.

Os arquivos são enviados em pedaços (chunks) e gravados em DATA_DIR. Um envio
interrompido continua de onde parou. A página /arquivos (senha própria) lista e baixa.
"""
import hmac
import json
import os
import re
import secrets
import shutil
import threading
import time
import unicodedata
from collections import defaultdict
from functools import wraps
from pathlib import Path
from urllib.parse import unquote

from flask import Flask, jsonify, request, send_from_directory, session
from waitress import serve

APP_ROOT = Path(__file__).parent.resolve()
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
PARTIAL_DIR = DATA_DIR / ".partial"
PASSWORD = os.environ.get("UPLOAD_PASSWORD", "")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")  # vazio = /arquivos desativado
CHUNK_SIZE = int(os.environ.get("CHUNK_SIZE_MB", 16)) * 1024 * 1024
PARTIAL_TTL = int(os.environ.get("PARTIAL_TTL_DAYS", 7)) * 86400
UPLOAD_ID = re.compile(r"[0-9a-f]{32}")

PARTIAL_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = CHUNK_SIZE
app.secret_key = secrets.token_bytes(32)  # reiniciar o servidor encerra as sessões
app.config.update(SESSION_COOKIE_NAME="fileshare_admin", SESSION_COOKIE_SAMESITE="Strict")

locks = defaultdict(threading.Lock)  # um por envio
publish_lock = threading.Lock()


def error(message, status, **extra):
    return jsonify({"error": message, **extra}), status


def safe_filename(name):
    """Mantém acentos e espaços, mas remove caminhos e caracteres problemáticos."""
    name = unicodedata.normalize("NFC", name).replace("\\", "/").split("/")[-1]
    name = re.sub(r'[\x00-\x1f\x7f<>:"|?*]', "_", name).strip().lstrip(".")
    stem, ext = os.path.splitext(name)
    ext = ext.encode()[:32].decode(errors="ignore")
    stem = stem.encode()[:200].decode(errors="ignore")  # limite de 255 bytes do disco
    return (stem + ext) or "arquivo"


def publish(part, name):
    """Move o arquivo completo pra DATA_DIR sem sobrescrever o que já existe."""
    stem, ext = os.path.splitext(name)
    with publish_lock:
        target, n = DATA_DIR / name, 1
        while target.exists():
            target, n = DATA_DIR / f"{stem} ({n}){ext}", n + 1
        part.rename(target)
    return target.name


def cleanup_partials():
    limit = time.time() - PARTIAL_TTL
    for meta in PARTIAL_DIR.glob("*.json"):
        part = meta.with_suffix(".part")
        try:
            if max(p.stat().st_mtime for p in (meta, part) if p.exists()) < limit:
                part.unlink(missing_ok=True)
                meta.unlink(missing_ok=True)
        except (FileNotFoundError, ValueError):
            pass


def finish(upload_id, meta):
    meta["saved_as"] = publish(PARTIAL_DIR / f"{upload_id}.part", meta["name"])
    (PARTIAL_DIR / f"{upload_id}.json").write_text(json.dumps(meta))
    app.logger.warning("Recebido: %s (%d bytes)", meta["saved_as"], meta["size"])


def status(upload_id, meta):
    done = "saved_as" in meta
    part = PARTIAL_DIR / f"{upload_id}.part"
    offset = meta["size"] if done else part.stat().st_size
    return jsonify({"offset": offset, "done": done, "saved_as": meta.get("saved_as")})


@app.before_request
def check_password():
    path = request.path
    if PASSWORD and path.startswith("/api/") and path != "/api/config" \
            and not path.startswith("/api/admin/"):
        sent = unquote(request.headers.get("X-Upload-Password", ""))
        if not hmac.compare_digest(sent.encode(), PASSWORD.encode()):
            return error("Senha incorreta", 401)


@app.get("/api/config")
def config():
    return jsonify({"chunkSize": CHUNK_SIZE, "passwordRequired": bool(PASSWORD)})


@app.put("/api/uploads/<upload_id>")
def start_upload(upload_id):
    """Cria o envio, ou informa até onde ele já chegou."""
    data = request.get_json(silent=True) or {}
    name, size = data.get("name"), data.get("size")
    if not UPLOAD_ID.fullmatch(upload_id) or not isinstance(name, str) \
            or type(size) is not int or size < 0:
        return error("Pedido inválido", 400)

    with locks[upload_id]:
        meta_file = PARTIAL_DIR / f"{upload_id}.json"
        part = PARTIAL_DIR / f"{upload_id}.part"
        if meta_file.exists():
            meta = json.loads(meta_file.read_text())
            if meta["size"] == size and ("saved_as" in meta or part.exists()):
                return status(upload_id, meta)

        cleanup_partials()
        if size > shutil.disk_usage(DATA_DIR).free:
            return error("Sem espaço em disco no servidor", 507)
        meta = {"name": safe_filename(name), "size": size}
        meta_file.write_text(json.dumps(meta))
        part.write_bytes(b"")
        if size == 0:
            finish(upload_id, meta)
        return status(upload_id, meta)


@app.patch("/api/uploads/<upload_id>")
def append_chunk(upload_id):
    """Anexa um pedaço (corpo binário) a partir de ?offset=N."""
    if not UPLOAD_ID.fullmatch(upload_id):
        return error("Pedido inválido", 400)
    with locks[upload_id]:
        meta_file = PARTIAL_DIR / f"{upload_id}.json"
        part = PARTIAL_DIR / f"{upload_id}.part"
        if not meta_file.exists():
            return error("Envio não encontrado", 404)
        meta = json.loads(meta_file.read_text())
        if "saved_as" in meta:
            return status(upload_id, meta)

        current = part.stat().st_size
        if request.args.get("offset", type=int) != current:
            return error("Posição fora de sincronia", 409, offset=current)
        chunk = request.get_data(cache=False)
        if current + len(chunk) > meta["size"]:
            return error("Dados além do tamanho do arquivo", 400)
        try:
            with part.open("ab") as f:
                f.write(chunk)
        except OSError:
            os.truncate(part, current)
            return error("Falha ao gravar (disco cheio?)", 507)

        if current + len(chunk) == meta["size"]:
            finish(upload_id, meta)
        return status(upload_id, meta)


def admin_only(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not ADMIN_PASSWORD or not session.get("admin"):
            return error("Acesso restrito", 401)
        return view(*args, **kwargs)
    return wrapper


@app.post("/api/admin/login")
def login():
    if not ADMIN_PASSWORD:
        return error("Página desativada: defina ADMIN_PASSWORD no servidor", 403)
    data = request.get_json(silent=True)
    sent = str(data.get("password", "")) if isinstance(data, dict) else ""
    if not hmac.compare_digest(sent.encode(), ADMIN_PASSWORD.encode()):
        time.sleep(1)  # atrasa tentativa e erro
        return error("Senha incorreta", 401)
    session["admin"] = True
    return "", 204


@app.post("/api/admin/logout")
def logout():
    session.clear()
    return "", 204


def downloadable(path):
    return not path.name.startswith(".") and not path.is_symlink() and path.is_file()


@app.get("/api/admin/files")
@admin_only
def list_files():
    uploading, files = [], []
    for meta_file in PARTIAL_DIR.glob("*.json"):
        try:
            meta = json.loads(meta_file.read_text())
            if "saved_as" in meta:
                continue
            part = meta_file.with_suffix(".part").stat()
        except (OSError, ValueError):  # envio terminou ou está sendo gravado agora
            continue
        uploading.append({"name": meta["name"], "size": meta["size"], "received": part.st_size,
                          "idle": max(0, time.time() - part.st_mtime)})
    for path in DATA_DIR.iterdir():
        try:
            if downloadable(path):
                info = path.stat()
                files.append({"name": path.name, "size": info.st_size, "modified": info.st_mtime})
        except OSError:
            continue
    uploading.sort(key=lambda u: u["idle"])
    files.sort(key=lambda f: f["modified"], reverse=True)
    return jsonify({"uploading": uploading, "files": files,
                    "free": shutil.disk_usage(DATA_DIR).free})


@app.get("/api/admin/files/<name>")
@admin_only
def download(name):
    if not downloadable(DATA_DIR / name):
        return error("Arquivo não encontrado", 404)
    # conditional=True atende Range, então o navegador consegue retomar o download
    return send_from_directory(DATA_DIR, name, as_attachment=True, conditional=True,
                               mimetype="application/octet-stream")


@app.get("/arquivos")
def files_page():
    return send_from_directory(APP_ROOT, "arquivos.html")


@app.get("/")
def index():
    return send_from_directory(APP_ROOT, "index.html")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    cleanup_partials()
    print(f"FileShare em http://0.0.0.0:{port} — arquivos em {DATA_DIR}", flush=True)
    serve(app, host="0.0.0.0", port=port, threads=8,
          max_request_body_size=CHUNK_SIZE + 1024 * 1024)
