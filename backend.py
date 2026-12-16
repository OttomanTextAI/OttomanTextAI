import base64
import hashlib
import json
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from flask_bcrypt import Bcrypt
import time
import random
from models import (
    db,
    User,
    TokenBlocklist,
    Document,
    DocumentText,
    DocumentAnalysis,
    DocumentEntity,
    Note,
    ContactMessage,
)
import cv2
import numpy as np
import requests
from dotenv import load_dotenv
from flask import Flask, g, jsonify, request, send_file
from flask_cors import CORS
from werkzeug.exceptions import RequestEntityTooLarge
import openai
from openai import OpenAI

from src.common.config import load_yaml_config
from src.common.access import (
    KIND_GUEST,
    AccessTokenError,
    decode_guest_token,
    decode_member_token,
    guest_signing_key,
    issue_guest_token,
    secret_problems,
    secret_usable,
    token_kind,
)
from src.common.rate_limits import (
    COST_DOC_AI,
    COST_ENHANCE,
    COST_ENV_PREFIX,
    COST_SHORT_AI,
    COST_TRANSLATE,
    ProxyHeaderProbe,
    QuotaGuard,
    QuotaUnavailableError,
    build_limiter,
    configure_trusted_proxy,
    describe_proxy_headers,
    hash_identifier,
    limit_disabled,
    limit_value,
    proxy_probe_enabled,
    storage_scheme,
    storage_uri,
)
from limits import parse_many
from src.common.errors import (
    error_id as error_reference,
    log_error,
    safe_api_fields,
    safe_error_details,
    safe_error_summary,
    safe_traceback,
)
from src.image_enhancement.enhance import enhance_image
import jwt
from datetime import datetime, timedelta
import uuid
from functools import wraps

from src.ai.rag.retriever import DocumentRetriever
from src.ai.rag.embeddings import DEFAULT_EMBEDDING_MODEL
from src.ai.rag.retriever_cache import (
    RagIndexBusyError,
    RetrieverCache,
    normalize_document_text,
)
from src.ai.assistant.qa import DocumentQA
from src.ai.analysis.selected_text import SelectedTextAnalyzer
from src.ai.analysis.suggestions import AISuggestionGenerator
from src.ai.analysis.word_alternatives import WordAlternativesGenerator
from src.ai.analysis.entity_info import EntityInfoGenerator
from src.ai.assistant.question_generator import DocumentQuestionGenerator
from src.ai.analysis.research import ResearchSuggestionGenerator
from src.ai.filters.entity_filter import EntityFilterClassifier
from src.ai.analysis.suggestion_review import SuggestionReviewer
from src.ai.analysis.predictions import DocumentPredictionGenerator
from src.ai.analysis.five_w_one_h import FiveWOneHAnalyzer

from werkzeug.utils import secure_filename
from supabase import create_client
# Loads RELAY_API_KEY / RELAY_BASE_URL / GEMINI_API_KEY from a local .env for
# development. In production (Render) these are set directly as environment
# variables and no .env file is present, so this is a no-op there.
load_dotenv()

app = Flask(__name__)

app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
db.init_app(app)
bcrypt = Bcrypt(app)
if os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_SERVICE_KEY"):
    supabase_client = create_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_KEY"))
else:
    supabase_client = None
    print(
        "[startup] UYARI: SUPABASE_URL / SUPABASE_SERVICE_KEY tanımlı değil — "
        "dosya yükleme/silme/güncelleme endpoint'leri çalışmayacak, ama "
        "backend'in geri kalanı normal çalışmaya devam edecek.",
        flush=True,
    )

ALLOWED_DOCUMENT_EXTENSIONS = {"pdf", "doc", "docx", "txt", "jpg", "jpeg", "png", "webp"}
DOCUMENTS_BUCKET = "documents"
AVATARS_BUCKET = "avatars"

# --- RAG index isolation -------------------------------------------------
# There is intentionally NO global "current document". Every RAG request
# carries its own document text and is answered from an index built for
# exactly that text (see src/ai/rag/retriever_cache.py). Missing or
# invalid text never falls back to a previously indexed document.
RAG_CHUNK_SIZE = 1000
RAG_CHUNK_OVERLAP = 200

# Upper bound for a document's text in RAG requests. /api/translate is
# capped at max_tokens=12000 per model call (configs/llm.yaml) and the
# split-image strategy merges at most two such calls, so the translated
# text is at most ~24k tokens, i.e. roughly 100k characters of Turkish.
# 200k characters leaves ~2x headroom so no existing long document is
# rejected, while keeping one index at ~250 chunks, a single embeddings
# request well below the provider's per-request input limits.
RAG_MAX_DOCUMENT_CHARS = int(os.getenv("RAG_MAX_DOCUMENT_CHARS", "200000"))

rag_retriever_cache = RetrieverCache(
    retriever_factory=lambda: DocumentRetriever(
        chunk_size=RAG_CHUNK_SIZE,
        overlap=RAG_CHUNK_OVERLAP,
    ),
    embedding_model=DEFAULT_EMBEDDING_MODEL,
    chunk_size=RAG_CHUNK_SIZE,
    overlap=RAG_CHUNK_OVERLAP,
    max_entries=int(os.getenv("RAG_CACHE_MAX_ENTRIES", "32")),
    ttl_seconds=float(os.getenv("RAG_CACHE_TTL_SECONDS", "1800")),
    # Memory is ~52 KB per cached chunk (1536-dim float lists, measured),
    # so 1500 chunks caps the cache at roughly 80 MB per worker. A
    # 200k-char document is ~256 chunks, so ~5 maximum-size documents
    # (or many typical ones) fit; larger documents are served uncached.
    max_total_chunks=int(os.getenv("RAG_CACHE_MAX_TOTAL_CHUNKS", "1500")),
    # Each build holds a whole embeddings response (~37 MB transient for
    # a maximum-size document): at most this many builds per worker, and
    # no request waits longer than RAG_BUILD_WAIT_SECONDS for a slot.
    max_concurrent_builds=int(os.getenv("RAG_MAX_CONCURRENT_BUILDS", "2")),
    build_wait_seconds=float(os.getenv("RAG_BUILD_WAIT_SECONDS", "20")),
)

RAG_NO_DOCUMENT_REPLY = (
    "Belge hakkında yardımcı olabilmem için "
    "önce bir belgenin işlenmesi gerekiyor."
)
RAG_DOCUMENT_TOO_LONG_ERROR = (
    "Belge metni çok uzun "
    f"(en fazla {RAG_MAX_DOCUMENT_CHARS} karakter)."
)


def _request_document_text(data, field="document_text"):
    """Document text from this request only; "" if missing or not a string."""
    if not isinstance(data, dict):
        return ""

    return normalize_document_text(data.get(field))


def _get_rag_retriever(document_text, wait_seconds=None):
    """
    Indexed retriever for exactly this text (cached per worker).
    Callers must check emptiness and length first. Raises
    RagIndexBusyError when no indexing slot is free in time.
    """
    return rag_retriever_cache.get_or_build(document_text, wait_seconds=wait_seconds)


def _rag_busy_response():
    response = jsonify(
        {
            "error": (
                "Belge şu anda yoğunluk nedeniyle hazırlanamıyor. "
                "Lütfen birkaç saniye sonra tekrar deneyin."
            ),
            "code": "rag_busy",
        }
    )
    response.status_code = 503
    response.headers["Retry-After"] = "5"
    return response


def _new_document_qa(retriever, model):
    # A fresh DocumentQA per request: it may switch self.model on
    # fallback, and that must never carry over to other users.
    return DocumentQA(retriever=retriever, model=model)

# Osmanlıca sözlük (bkz. /api/dictionary/search) — 29k kelime, uygulama
# başlarken bir kez belleğe okunuyor; her istekte diskten okunmuyor. Basit
# bir liste taraması (word.lower() üzerinde başta-eşleşme/içerir) 29k satır
# için de tek istekte birkaç milisaniyeyi geçmiyor, ayrı bir indeks
# yapısına (trie vb.) gerek duyulmadı.
DICTIONARY_PATH = Path(__file__).resolve().parent / "data" / "processed" / "osmanlica_sozluk.json"
try:
    with open(DICTIONARY_PATH, encoding="utf-8") as f:
        DICTIONARY_ENTRIES = json.load(f)
except Exception:
    DICTIONARY_ENTRIES = []
    print(f"[startup] UYARI: Sözlük verisi yüklenemedi ({DICTIONARY_PATH}) — /api/dictionary/search boş sonuç dönecek.", flush=True)

# Türkçe'ye özgü büyük/küçük harf kuralları (İ/i, I/ı) standart .lower()'da
# yanlış eşleşir (örn. "İstanbul".lower() -> "i̇stanbul", noktalı i kalır);
# arama karşılaştırması için burada elle çeviriliyor.
_TR_LOWER_MAP = str.maketrans("İIÇĞÖŞÜ", "iıçğöşü")

# Sözlükteki Osmanlıca şapkalı ünlüler (â, î, û) kullanıcının düz yazdığı
# harflerle (a, i, u) eşleşsin diye arama karşılaştırmasında bu şapkalar
# siliniyor — ör. "ab" yazınca "âb-ı hayat" da bulunabilsin. Gösterilen
# kelimenin kendisi (entry["word"]) hiç değişmiyor, sadece bu normalize
# edilmiş hâli karşılaştırmada kullanılıyor.
_ACCENT_FOLD_MAP = str.maketrans("âîûÂÎÛ", "aiuaiu")


def turkish_lower(text):
    return text.translate(_TR_LOWER_MAP).lower()


def normalize_for_search(text):
    return turkish_lower(text).translate(_ACCENT_FOLD_MAP)

# All /api/* routes (enhance, translate, assistant, health) share this one
# allowlist so a route can never end up with looser or stricter CORS than
# the others.
ALLOWED_ORIGINS = [
    "https://ottomantextai.github.io",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]
CORS(
    app,
    resources={r"/api/*": {"origins": ALLOWED_ORIGINS}},
    # Lets the frontend read how long to wait after a 429.
    expose_headers=["Retry-After"],
)

# A phone-camera photo can be tens of MB. Without a cap, a very large
# upload can run enhance_image() long/heavy enough to hit the gunicorn
# worker timeout or the platform's memory limit — the worker dies mid
# request with no HTTP response at all, which the browser then reports
# as a misleading "blocked by CORS policy" error instead of a clear one.
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024  # 20 MB


@app.errorhandler(RequestEntityTooLarge)
def handle_request_entity_too_large(error):
    return jsonify(
        {
            "error": "Yüklenen dosya çok büyük (limit: 20MB)."
        }
    ), 413


# --- Member / guest access control ---------------------------------------
# Members use the login JWT; guests use a short-lived token from
# POST /api/auth/guest (see src/common/access.py). Both travel in the
# "Authorization: Bearer" header (no cookies, so GitHub Pages -> Render
# cross-origin requests need no credentials mode).
#
# A member token that is expired, revoked or invalid is rejected with
# 401: it never silently becomes guest access.
#
# GUEST_TOKEN_REQUIRED=false (default, rollout mode): a request with NO
# Authorization header is still served as "anonymous". Any token that is
# sent must be valid. Set it to true once the frontend sends tokens.

_SECRET_PROBLEM_TEXT = {
    "missing": "tanımlı değil veya boş",
    "placeholder": "örnek/varsayılan bir değer",
    "low_variety": "çok az farklı karakter içeriyor",
    "short": "en az 32 bayt olmalı",
    "surrounding_whitespace": "başında/sonunda boşluk var",
}


def _report_secret_config():
    """Startup check of the signing keys. Values are never printed."""
    member_problems = secret_problems(os.getenv("JWT_SECRET_KEY"))

    if not secret_usable(os.getenv("JWT_SECRET_KEY")):
        print(
            "[startup] HATA: JWT_SECRET_KEY kullanılamaz ("
            + ", ".join(_SECRET_PROBLEM_TEXT[p] for p in member_problems)
            + ") — üye girişi ve misafir oturumu 503 ile kapalı kalacak.",
            flush=True,
        )
    elif member_problems:
        print(
            "[startup] UYARI: JWT_SECRET_KEY zayıf ("
            + ", ".join(_SECRET_PROBLEM_TEXT[p] for p in member_problems)
            + "). Mevcut oturumlar bozulmasın diye kullanılıyor; "
            "güçlü bir anahtarla değiştirilmesi önerilir.",
            flush=True,
        )

    guest_secret = os.getenv("GUEST_TOKEN_SECRET")
    if guest_secret:
        guest_problems = secret_problems(guest_secret)
        if guest_secret == os.getenv("JWT_SECRET_KEY"):
            guest_problems.append("same_as_member")
        if guest_problems:
            print(
                "[startup] UYARI: GUEST_TOKEN_SECRET kullanılmıyor ("
                + ", ".join(
                    _SECRET_PROBLEM_TEXT.get(p, "JWT_SECRET_KEY ile aynı")
                    for p in guest_problems
                )
                + "); misafir anahtarı JWT_SECRET_KEY'den türetiliyor.",
                flush=True,
            )


_report_secret_config()


def _guest_token_required():
    value = os.getenv("GUEST_TOKEN_REQUIRED", "false")
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _guest_signing_key():
    return guest_signing_key(
        os.getenv("JWT_SECRET_KEY"),
        os.getenv("GUEST_TOKEN_SECRET"),
    )


# --- Rate limiting (see src/common/rate_limits.py) -------------------------
# Client IP: TRUSTED_PROXY_COUNT is unset by default, so the IP is NOT
# verified, no forwarding header is trusted and every IP-keyed limit uses
# one shared total ("ip:unverified"). The system is not fully protected
# until the Render proxy chain is verified and TRUSTED_PROXY_COUNT is set.
TRUSTED_PROXY_COUNT, PROXY_IP_VERIFIED = configure_trusted_proxy(
    app, os.getenv("TRUSTED_PROXY_COUNT")
)


def _client_ip():
    # Real client only when PROXY_IP_VERIFIED; otherwise possibly the
    # last proxy's address. Never logged.
    return request.remote_addr or "unknown"


def _ip_rate_key():
    if not PROXY_IP_VERIFIED:
        return "ip:unverified"
    return "ip:" + hash_identifier(_client_ip())


# Default storage memory:// -> counters are PER WORKER (N workers ->
# limits effectively N times higher) and reset on restart / deploy /
# instance sleep. RATE_LIMIT_STORAGE_URI=redis://... shares them; if Redis
# is unreachable the same limits apply per worker until it recovers.
limiter = build_limiter(app, key_func=_ip_rate_key)

# Pre-execution reservation for the cost classes, guest issuance and the
# manually counted limits (see QuotaGuard). Uses the limiter's storage,
# falls back to per-worker memory if that storage fails.
quota_guard = QuotaGuard(primary_provider=lambda: limiter.limiter)

print(
    "[startup] Rate limiting: "
    f"{'açık' if limiter.enabled else 'KAPALI'}, "
    f"depolama={storage_scheme(storage_uri())}"
    f"{' (worker başına sayaç)' if storage_scheme(storage_uri()) == 'memory' else ''}, "
    + (
        f"istemci IP doğrulandı (TRUSTED_PROXY_COUNT={TRUSTED_PROXY_COUNT})."
        if PROXY_IP_VERIFIED
        else "istemci IP DOĞRULANMADI — IP limitleri ortak toplam kota olarak "
        "çalışıyor; sistem tam korumalı değil."
    ),
    flush=True,
)

_proxy_header_probe = ProxyHeaderProbe(limit=20)


@app.before_request
def _probe_proxy_headers():
    # Off by default (PROXY_HEADER_PROBE). Logs only the header SHAPE
    # (counts, address classes): never raw addresses or header values.
    if not proxy_probe_enabled() or not _proxy_header_probe.should_log():
        return None

    original = request.environ.get("werkzeug.proxy_fix.orig", {})
    print(
        "[proxy-probe] "
        + describe_proxy_headers(
            original.get("REMOTE_ADDR", request.remote_addr),
            request.headers,
            os.getenv("PROXY_PROBE_EXPECTED_IP"),
        ),
        flush=True,
    )
    return None


def _principal_kind():
    return (getattr(g, "principal", None) or {}).get("kind")


def _is_member():
    return _principal_kind() == "member"


def _principal_rate_key():
    return getattr(g, "rate_limit_key", None) or ("anon:" + _ip_rate_key())


def _system_rate_key():
    return "system"


_RATE_LIMIT_MESSAGES = {
    COST_TRANSLATE: "Çeviri için istek sınırına ulaşıldı.",
    COST_ENHANCE: "Görüntü iyileştirme için istek sınırına ulaşıldı.",
    COST_DOC_AI: "Belge asistanı ve analiz araçları için istek sınırına ulaşıldı.",
    COST_SHORT_AI: "Kelime ve seçili metin araçları için istek sınırına ulaşıldı.",
    "auth-failure": "Çok fazla geçersiz oturum isteği gönderildi.",
    "guest-issue": "Çok fazla misafir oturumu başlatıldı.",
    "login": "Çok fazla giriş denemesi yapıldı.",
    "register": "Çok fazla kayıt denemesi yapıldı.",
    "contact": "Çok fazla mesaj gönderildi.",
    "dictionary": "Sözlükte çok fazla arama yapıldı.",
    "member": "Çok fazla istek gönderildi.",
}
_AI_COST_CLASSES = set(COST_ENV_PREFIX)


def _human_wait(seconds):
    if seconds < 120:
        return f"{seconds} saniye"
    if seconds < 7200:
        return f"yaklaşık {math.ceil(seconds / 60)} dakika"
    return f"yaklaşık {math.ceil(seconds / 3600)} saat"


def _rate_limited_response(scope, limit_type, retry_after):
    retry_after = max(1, int(retry_after))
    message = _RATE_LIMIT_MESSAGES.get(scope, "Çok fazla istek gönderildi.")

    if limit_type == "system":
        message = "Bu araç şu anda çok yoğun kullanılıyor. " + message

    message += f" Lütfen {_human_wait(retry_after)} sonra tekrar deneyin."

    if (
        scope in _AI_COST_CLASSES
        and limit_type != "system"
        and not _is_member()
    ):
        message += " Üye girişi yaparak daha yüksek limitlerle devam edebilirsiniz."

    response = jsonify(
        {
            "error": message,
            "code": "rate_limited",
            "scope": scope,
            "retry_after": retry_after,
        }
    )
    response.status_code = 429
    response.headers["Retry-After"] = str(retry_after)
    return response


@app.errorhandler(429)
def handle_rate_limited(error):
    limit = getattr(error, "limit", None)
    label = getattr(limit, "error_message", None)
    label = label if isinstance(label, str) and label else "member|user"
    scope, _, limit_type = label.partition("|")

    retry_after = 60
    try:
        current = limiter.current_limit
        if current is not None:
            # reset_at is already rounded up by Flask-Limiter.
            retry_after = int(current.reset_at - time.time())
    except Exception:
        pass

    return _rate_limited_response(scope, limit_type or "user", retry_after)


_QUOTA_UNAVAILABLE = object()


def _reserve_quotas(requests):
    """
    requests: [(RATE_LIMIT name, key, scope, limit_type), ...] in check
    order. None if all were counted; (limit_type, retry_after) if one is
    exceeded; _QUOTA_UNAVAILABLE if no counter storage works at all.
    """
    if not limiter.enabled or not requests:
        return None

    try:
        breach = quota_guard.reserve(
            [(limit_value(name), key, scope) for name, key, scope, _ in requests]
        )
    except QuotaUnavailableError:
        print("[rate-limit] HATA: hiçbir sayaç deposu kullanılamıyor.", flush=True)
        return _QUOTA_UNAVAILABLE

    if breach is None:
        return None

    index, retry_after = breach
    return requests[index][3], retry_after


def _quota_unavailable_response():
    return jsonify(
        {
            "error": "İstek sınırı denetimi şu anda yapılamıyor. Lütfen biraz sonra tekrar deneyin.",
            "code": "rate_limit_unavailable",
        }
    ), 503


def _hit_named_limit(name, scope, key):
    """
    Count one request against RATE_LIMIT_<name> outside a decorator, in
    the same buckets the decorators use (memory fallback if the storage
    fails). Seconds to wait if exceeded, else None. Only if no storage
    works at all the request is not limited (cheap paths only).
    """
    outcome = _reserve_quotas([(name, key, scope, "user")])
    if outcome is None or outcome is _QUOTA_UNAVAILABLE:
        return None
    return outcome[1]


def _auth_failure_response(message, code):
    """
    401 for a request that presented an unusable token. Such requests never
    count against AI quotas, but too many of them from one client give 429.
    """
    name = "AUTH_FAILURE_IP" if PROXY_IP_VERIFIED else "AUTH_FAILURE_IP_UNVERIFIED"
    retry_after = _hit_named_limit(name, "auth-failure:ip", _ip_rate_key())

    if retry_after is not None:
        return _rate_limited_response("auth-failure", "ip", retry_after)

    return _auth_error(message, code)


def _ip_limit_name(name):
    return name if PROXY_IP_VERIFIED else f"{name}_UNVERIFIED"


def _apply_in_order(decorators):
    """
    Flask-Limiter checks a view's limits in registration order (within the
    same time granularity), so the first decorator in the list is applied
    first, i.e. checked first.
    """
    def decorate(view):
        for decorator in decorators:
            view = decorator(view)
        return view

    return decorate


def cost_limited(cost_class):
    """
    Quotas of one cost class, shared by all endpoints of the class:
      - per principal (member: user id; guest: sid; anonymous: IP key)
      - per IP for guests + anonymous callers together, so a new guest
        token never brings a fresh quota (members are exempt)
      - system-wide total for everyone (RATE_LIMIT_<CLASS>_SYSTEM)
    Must sit BELOW the access decorator, so that requests rejected with
    401 are never counted here.

    All of them are checked and counted together BEFORE the view runs
    (QuotaGuard.reserve): a request over any quota consumes none, and
    concurrent requests cannot exceed a quota. If no counter storage
    works at all, the request is refused (503) rather than run unlimited.
    """
    prefix = COST_ENV_PREFIX[cost_class]

    def decorate(view):
        @wraps(view)
        def limited(*args, **kwargs):
            requests = [
                (
                    f"{prefix}_MEMBER" if _is_member() else f"{prefix}_GUEST",
                    _principal_rate_key(),
                    f"{cost_class}:principal",
                    "user",
                )
            ]
            if not _is_member():
                requests.append(
                    (_ip_limit_name(f"{prefix}_IP"), _ip_rate_key(), f"{cost_class}:ip", "ip")
                )
            if not limit_disabled(f"{prefix}_SYSTEM"):
                requests.append(
                    (f"{prefix}_SYSTEM", _system_rate_key(), f"{cost_class}:system", "system")
                )

            outcome = _reserve_quotas(requests)
            if outcome is _QUOTA_UNAVAILABLE:
                return _quota_unavailable_response()
            if outcome is not None:
                limit_type, retry_after = outcome
                return _rate_limited_response(cost_class, limit_type, retry_after)

            return view(*args, **kwargs)

        return limited

    return decorate


def member_limited(*names):
    """Per-user limits for member-only endpoints (below @token_required)."""
    decorators = [
        limiter.shared_limit(
            lambda: limit_value("MEMBER_GENERAL"),
            scope="member:general",
            key_func=_principal_rate_key,
            error_message="member|user",
        )
    ]
    for name in names:
        decorators.append(
            limiter.shared_limit(
                lambda name=name: limit_value(name),
                scope=f"member:{name.lower()}",
                key_func=_principal_rate_key,
                error_message="member|user",
            )
        )

    return _apply_in_order(decorators)


def ip_limited(name, scope):
    """Per-IP limit (a shared total while the IP is unverified)."""
    return limiter.shared_limit(
        lambda: limit_value(_ip_limit_name(name)),
        scope=f"{scope}:ip",
        key_func=_ip_rate_key,
        error_message=f"{scope}|ip",
    )


def _login_account():
    data = request.get_json(silent=True)
    email = data.get("email") if isinstance(data, dict) else None
    email = email.strip().lower() if isinstance(email, str) else ""
    return "account:" + hash_identifier(email) if email else ""


def _login_account_key():
    return _login_account() or "account:none"


def _login_account_ip_key():
    return f"{_login_account_key()}|{_ip_rate_key()}"


def _login_failed(response):
    return response.status_code == 401


def _request_bearer_token():
    """
    (token, present). present=False only when no Authorization header was
    sent at all; a header that is not a usable Bearer token gives
    (None, True) and must be rejected, not treated as anonymous.
    """
    auth_header = request.headers.get("Authorization")

    if auth_header is None:
        return None, False

    if not auth_header.startswith("Bearer "):
        return None, True

    token = auth_header[len("Bearer "):].strip()
    return (token or None), True


def _verify_member_token(token):
    """(user, payload) for a valid, non-revoked member token."""
    payload = decode_member_token(token, os.getenv("JWT_SECRET_KEY"))

    if TokenBlocklist.query.filter_by(jti=payload["jti"]).first():
        raise AccessTokenError("member_token_revoked")

    user = db.session.get(User, payload["user_id"])

    if not user:
        raise AccessTokenError("member_user_not_found")

    return user, payload


def _auth_error(message, code):
    return jsonify({"error": message, "code": code}), 401


def _auth_unavailable():
    # Server misconfiguration (no usable signing key): 503, not 401, so
    # the frontend does not end a member's session because of it.
    return jsonify(
        {
            "error": "Oturum servisi şu anda kullanılamıyor. Lütfen daha sonra tekrar deneyin.",
            "code": "auth_unavailable",
        }
    ), 503


_MEMBER_OR_GUEST_AUTH_MESSAGES = {
    "member_token_expired": "Oturumunuzun süresi dolmuş, tekrar giriş yapın.",
    "member_token_revoked": "Bu oturum sonlandırılmış, tekrar giriş yapın.",
    "member_user_not_found": "Kullanıcı bulunamadı, tekrar giriş yapın.",
    "member_token_invalid": "Geçersiz oturum, tekrar giriş yapın.",
    "guest_token_expired": "Misafir oturumunun süresi doldu.",
    "guest_token_invalid": "Geçersiz misafir oturumu.",
    "guest_token_required": "Bu işlem için oturum gerekiyor.",
    "token_invalid": "Geçersiz oturum.",
}


def member_or_guest_required(f):
    """
    Allow members and guests. Sets g.principal and g.rate_limit_key used
    by the rate limits below it. The view's signature is unchanged.
    """
    @wraps(f)
    def decorated(*args, **kwargs):
        if request.method == "OPTIONS":
            return app.make_default_options_response()

        token, present = _request_bearer_token()

        try:
            if not present:
                if _guest_token_required():
                    raise AccessTokenError("guest_token_required")

                principal = {"kind": "anonymous", "id": _client_ip()}
                rate_limit_key = "anon:" + _ip_rate_key()
            elif token is None:
                raise AccessTokenError("token_invalid")
            elif token_kind(token) == KIND_GUEST:
                guest_key = _guest_signing_key()
                if guest_key is None:
                    raise AccessTokenError("auth_unavailable")
                payload = decode_guest_token(token, guest_key)
                principal = {"kind": "guest", "id": payload["sid"]}
                rate_limit_key = f"guest:{payload['sid']}"
            else:
                user, _ = _verify_member_token(token)
                principal = {"kind": "member", "id": user.id}
                rate_limit_key = f"user:{user.id}"
        except AccessTokenError as error:
            if error.code == "auth_unavailable":
                return _auth_unavailable()
            message = _MEMBER_OR_GUEST_AUTH_MESSAGES.get(
                error.code, _MEMBER_OR_GUEST_AUTH_MESSAGES["token_invalid"]
            )
            if not present:
                return _auth_error(message, error.code)
            return _auth_failure_response(message, error.code)

        g.principal = principal
        g.rate_limit_key = rate_limit_key
        g.client_ip = _client_ip()

        return f(*args, **kwargs)

    return decorated


@app.route("/api/auth/guest", methods=["POST"])
def issue_guest_session():
    """Anonymous, server-signed guest session token (6 hours)."""
    # Per-IP and system quotas, reserved together before a token is made.
    quota_requests = [
        (_ip_limit_name("GUEST_ISSUE_IP"), _ip_rate_key(), "guest-issue:ip", "ip")
    ]
    if not limit_disabled("GUEST_ISSUE_SYSTEM"):
        quota_requests.append(
            ("GUEST_ISSUE_SYSTEM", _system_rate_key(), "guest-issue:system", "system")
        )
    outcome = _reserve_quotas(quota_requests)
    if outcome is _QUOTA_UNAVAILABLE:
        return _quota_unavailable_response()
    if outcome is not None:
        return _rate_limited_response("guest-issue", outcome[0], outcome[1])

    try:
        token, _, expires_at = issue_guest_token(_guest_signing_key())
    except AccessTokenError as error:
        print("[auth/guest] Guest token key is not configured.", flush=True)
        return jsonify(
            {
                "error": "Misafir oturumu şu anda başlatılamıyor.",
                "code": error.code,
            }
        ), 503

    response = jsonify(
        {
            "token": token,
            "token_type": "Bearer",
            "expires_at": expires_at,
            "expires_in": expires_at - int(time.time()),
        }
    )
    response.headers["Cache-Control"] = "no-store"
    return response


LLM_CONFIG_PATH = Path(__file__).resolve().parent / "configs" / "llm.yaml"


def get_llm_config():
    """
    Load configs/llm.yaml (provider, model, generation params). Read fresh
    each call so editing the model there doesn't require a server restart.
    """
    return load_yaml_config(LLM_CONFIG_PATH)


def has_excessive_repetition(text, max_repeats=4, min_fragment_length=15):
    """
    Cheap guard against a model looping on the same sentence/line until it
    hits max_tokens, which truncates the JSON mid-object and would
    otherwise surface as a confusing "not valid JSON" error. Only flags a
    line/sentence that repeats several times, not incidental short phrases.
    """
    if not text:
        return False

    fragments = re.split(r"[\n.!?]+", text)
    seen_counts = {}

    for fragment in fragments:
        cleaned = fragment.strip()

        if len(cleaned) < min_fragment_length:
            continue

        seen_counts[cleaned] = seen_counts.get(cleaned, 0) + 1

        if seen_counts[cleaned] >= max_repeats:
            return True

    return False


def _build_messages(prompt, image_bytes):
    """Build the chat-completions message list for a single image."""
    encoded_image = base64.b64encode(image_bytes).decode("utf-8")

    return [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": prompt,
                },
                {
                    "type": "image_url",
                    "image_url": {
                        "url": (
                            "data:image/png;base64,"
                            + encoded_image
                        )
                    },
                },
            ],
        }
    ]


_SAFE_LOG_TOKEN = re.compile(r"[A-Za-z0-9_.:\-]{1,64}")


def _safe_log_token(value):
    """Identifier-like strings only (error codes, request ids); else None."""
    if isinstance(value, str) and _SAFE_LOG_TOKEN.fullmatch(value):
        return value

    return None


def _safe_relay_error_summary(error):
    """
    Loggable summary of an openai.APIStatusError without its free-text
    message or body, which may echo document content. code / type only
    from the known allowlist, request id only in a known id format
    (src/common/errors.py).
    """
    fields = safe_api_fields(error)

    try:
        body_chars = len(error.response.text)
    except Exception:
        body_chars = None

    return (
        f"status={fields['status']} "
        f"code={fields['code']} "
        f"type={fields['type']} "
        f"request_id={fields['request_id']} "
        f"body_chars={body_chars}"
    )


def _relay_completion(
    client,
    model,
    messages,
    temperature,
    max_tokens,
    max_attempts=3,
    retry_delays=(2, 5),
    label="translate",
):
    """
    Call RelayGPU once, retrying up to max_attempts times on transient
    timeout/connection/rate-limit/5xx errors (unchanged from the original
    single-call retry behavior). Returns
    {"ok": True, "raw_text": ..., "finish_reason": ...} on success, or
    {"ok": False, "message": <dict>, "status_code": <int>} describing the
    HTTP response the caller should return on a definitive failure.
    """
    for attempt in range(max_attempts):
        try:
            completion = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=120,
            )

            # Accessed defensively (not completion.choices[0].message...
            # directly): an abnormal relay response — e.g. an empty
            # choices list, or a message with no content attribute at
            # all — would otherwise raise IndexError/AttributeError here
            # and get swallowed by the caller's generic except Exception
            # with no logging, which is exactly the kind of silent
            # failure this function exists to avoid.
            choices = getattr(completion, "choices", None) or []
            choice = choices[0] if choices else None
            message = getattr(choice, "message", None) if choice else None
            raw_text = (getattr(message, "content", None) or "") if message else ""
            finish_reason = getattr(choice, "finish_reason", None) if choice else None

            # An empty content field with no exception raised is a
            # different failure mode than looping/truncation (e.g. a
            # content filter, a refusal, or a relay-side error folded
            # into the response instead of raised as an HTTP error).
            # finish_reason alone doesn't explain it, so dump the whole
            # completion object — that's the only place the real reason
            # (native_finish_reason, a refusal/error field, usage, etc.)
            # is likely to show up.
            if not raw_text:
                try:
                    completion_dump = completion.model_dump()
                except Exception:
                    completion_dump = str(completion)

                print(
                    f"[translate:{label}] Empty content in Relay "
                    f"response (finish_reason={finish_reason}, "
                    f"choices_count={len(choices)}). "
                    f"Full completion object: {completion_dump}",
                    flush=True,
                )

            return {
                "ok": True,
                "raw_text": raw_text,
                "finish_reason": finish_reason,
            }

        except (openai.APITimeoutError, openai.APIConnectionError) as error:
            if attempt < max_attempts - 1:
                delay = retry_delays[attempt]

                print(
                    f"[translate:{label}] Relay timeout/connection error. "
                    f"Retrying in {delay}s "
                    f"({attempt + 2}/{max_attempts})...",
                    flush=True,
                )

                time.sleep(delay)
                continue

            return {
                "ok": False,
                "message": {
                    "error": (
                        "Relay yanıt vermedi (zaman aşımı). "
                        "Lütfen birkaç saniye sonra tekrar deneyin."
                    )
                },
                "status_code": 504,
            }

        except openai.RateLimitError as error:
            if attempt < max_attempts - 1:
                delay = retry_delays[attempt]

                print(
                    f"[translate:{label}] Relay rate limit. "
                    f"Retrying in {delay}s "
                    f"({attempt + 2}/{max_attempts})...",
                    flush=True,
                )

                time.sleep(delay)
                continue

            return {
                "ok": False,
                "message": {
                    "error": "Relay API rate limit aşıldı.",
                    "details": safe_error_details(error),
                },
                "status_code": 429,
            }

        except openai.APIStatusError as error:
            if (
                error.status_code in {500, 502, 503, 504}
                and attempt < max_attempts - 1
            ):
                delay = retry_delays[attempt]

                print(
                    f"[translate:{label}] Relay temporary error "
                    f"{error.status_code}. "
                    f"Retrying in {delay}s "
                    f"({attempt + 2}/{max_attempts})...",
                    flush=True,
                )

                time.sleep(delay)
                continue

            # Never log the raw relay body: it can echo request content.
            # Only identifier-like fields (code/type/request id) and the
            # body size are logged; enough to diagnose quota/key/policy
            # errors from the Render logs.
            print(
                f"[translate:{label}] Relay API error "
                f"{_safe_relay_error_summary(error)}",
                flush=True,
            )

            return {
                "ok": False,
                "message": {
                    "error": "Model servisine yapılan istek başarısız oldu.",
                    "details": safe_error_details(error),
                },
                "status_code": error.status_code,
            }

    # Every branch above returns; kept only as a defensive fallback.
    return {
        "ok": False,
        "message": {"error": "Relay API yanıtı alınamadı."},
        "status_code": 502,
    }


def _get_relay_result(
    client,
    model,
    messages,
    temperature,
    max_tokens,
    max_repetition_attempts=2,
    repetition_retry_delay=1.5,
    label="main",
):
    """
    Get a usable response from RelayGPU, retrying the whole request up to
    max_repetition_attempts times when the model loops on the same
    phrase, gets cut off at the token limit, or returns something that
    isn't a usable ocr/trans JSON object at all (empty content, invalid
    JSON, missing fields — a relay-side hiccup deserves the same
    "just try again" treatment as a looping model). Returns
    {"ok": True, "parsed": <cleaned result dict>} on success,
    {"ok": False, "reason": "network", "message": ..., "status_code": ...}
    on a definitive API/network failure, or
    {"ok": False, "reason": "unusable"} if every attempt failed.
    """
    for repetition_attempt in range(max_repetition_attempts):
        call_result = _relay_completion(
            client,
            model,
            messages,
            temperature,
            max_tokens,
            label=label,
        )

        if not call_result["ok"]:
            return {
                "ok": False,
                "reason": "network",
                "message": call_result["message"],
                "status_code": call_result["status_code"],
            }

        raw_text = call_result["raw_text"]
        finish_reason = call_result["finish_reason"]

        failure_reason = None
        parsed = None

        if finish_reason == "length" or has_excessive_repetition(raw_text):
            failure_reason = (
                f"repetition detected (finish_reason={finish_reason})"
            )
        else:
            try:
                parsed = _parse_and_clean_relay_response(raw_text)
            except json.JSONDecodeError as error:
                failure_reason = f"invalid/empty JSON response ({error})"

            if parsed is None and failure_reason is None:
                failure_reason = "response missing ocr/trans fields"

        if failure_reason is not None:
            if repetition_attempt < max_repetition_attempts - 1:
                print(
                    f"[translate:{label}] Attempt "
                    f"{repetition_attempt + 2}/{max_repetition_attempts} "
                    f"due to {failure_reason}.",
                    flush=True,
                )

                time.sleep(repetition_retry_delay)
                continue

            print(
                f"[translate:{label}] Attempt "
                f"{repetition_attempt + 1}/{max_repetition_attempts} "
                f"failed ({failure_reason}), moving to next stage.",
                flush=True,
            )

            return {"ok": False, "reason": "unusable"}

        return {"ok": True, "parsed": parsed}

    return {"ok": False, "reason": "unusable"}


def _parse_and_clean_relay_response(raw_text):
    """
    Parse a raw model response into the cleaned result dict returned by
    /api/translate. Returns None if the model didn't produce usable
    ocr/trans content. Raises json.JSONDecodeError if the response isn't
    valid JSON and no {...} block could be recovered from it.
    """
    cleaned_text = raw_text.strip()

    if cleaned_text.startswith("```"):
        cleaned_text = (
            cleaned_text
            .replace("```json", "")
            .replace("```", "")
            .strip()
        )

    print(
        "[translate] RAW RELAY RESPONSE:",
        cleaned_text[:2000],
        flush=True,
    )

    try:
        parsed = json.loads(cleaned_text)
    except json.JSONDecodeError:
        # Some models add stray prose around the JSON object despite
        # instructions not to. Fall back to extracting the first
        # {...} block before giving up, so a well-behaved-but-chatty
        # response doesn't needlessly fail.
        json_match = re.search(r"\{[\s\S]*\}", cleaned_text)
        if not json_match:
            raise
        parsed = json.loads(json_match.group(0))

    if not parsed.get("ocr") or not parsed.get("trans"):
        return None

    result = {
        "ocr": parsed.get("ocr", ""),
        "trans": parsed.get("trans", ""),
    }

    optional_string_fields = [
        "translit",
        "trans_modern",
        "trans_en",
        "document_type",
        "style",
        "summary",
        "script_type",
        "script_purpose",
        "period_estimate",
        "date_hijri",
        "date_gregorian",
        "date_hijri_ocr",
        "date_gregorian_ocr",
        "notes",
        "title",
    ]

    for field in optional_string_fields:
        value = parsed.get(field)

        if isinstance(value, str) and value.strip():
            result[field] = value.strip()

    optional_list_fields = [
        "key_points",
        "keywords",
        "dates",
    ]

    for field in optional_list_fields:
        value = parsed.get(field)

        if isinstance(value, list):
            cleaned_list = [
                item.strip()
                for item in value
                if isinstance(item, str) and item.strip()
            ]

            if cleaned_list:
                result[field] = cleaned_list

    # people/places/concepts/events each have an index-aligned "*_ocr"
    # counterpart (e.g. people_ocr[i] is the Arabic-script spelling of
    # people[i]) that the frontend uses to highlight named entities inside
    # the Ottoman-script (ocr) column, where the Latin-script name itself
    # never appears in the text. Both lists are filtered together (instead
    # of via optional_list_fields above) so a dropped/empty base entry
    # can't desync the two lists' indices.
    paired_entity_fields = [
        ("people", "people_ocr"),
        ("places", "places_ocr"),
        ("concepts", "concepts_ocr"),
        ("events", "events_ocr"),
    ]

    for base_field, ocr_field in paired_entity_fields:
        base_value = parsed.get(base_field)
        ocr_value = parsed.get(ocr_field)
        ocr_value = ocr_value if isinstance(ocr_value, list) else []

        if not isinstance(base_value, list):
            continue

        cleaned_base = []
        cleaned_ocr = []

        for i, item in enumerate(base_value):
            if isinstance(item, str) and item.strip():
                cleaned_base.append(item.strip())
                ocr_item = ocr_value[i] if i < len(ocr_value) else None
                cleaned_ocr.append(ocr_item.strip() if isinstance(ocr_item, str) else "")

        if cleaned_base:
            result[base_field] = cleaned_base

            if any(cleaned_ocr):
                result[ocr_field] = cleaned_ocr

    # uncertain_lines is a list of {reference, guess} objects rather
    # than plain strings, so it needs its own cleanup pass instead of
    # optional_list_fields above. Parsed defensively since the model
    # may not follow the exact shape asked for in the prompt.
    uncertain_lines = parsed.get("uncertain_lines")

    if isinstance(uncertain_lines, list):
        cleaned_uncertain_lines = []

        for item in uncertain_lines:
            if isinstance(item, dict):
                reference = str(
                    item.get("reference")
                    or item.get("satir")
                    or ""
                ).strip()
                guess = str(
                    item.get("guess")
                    or item.get("tahmin")
                    or ""
                ).strip()

                if reference or guess:
                    cleaned_uncertain_lines.append(
                        {
                            "reference": reference,
                            "guess": guess,
                        }
                    )

            elif isinstance(item, str) and item.strip():
                cleaned_uncertain_lines.append(
                    {
                        "reference": item.strip(),
                        "guess": "",
                    }
                )

        if cleaned_uncertain_lines:
            result["uncertain_lines"] = cleaned_uncertain_lines

    confidence = parsed.get("confidence")

    if isinstance(confidence, (int, float)):
        result["confidence"] = max(
            0,
            min(100, round(confidence)),
        )

    return result


_ENTITY_CATEGORY_MAP = {
    "people": "person",
    "places": "place",
    "concepts": "concept",
    "key_points": "key_point",
}


def _replace_document_entities(document_id, parsed):
    # Belgelerim'deki Kişiler/Yerler/Kavramlar/Önemli Bilgiler bölümleri
    # için — yeniden analiz edildiğinde eski satırlar tekrarlanmasın diye
    # önce silinir.
    DocumentEntity.query.filter_by(document_id=document_id).delete()

    for field, category in _ENTITY_CATEGORY_MAP.items():
        for item in parsed.get(field) or []:
            db.session.add(DocumentEntity(
                document_id=document_id,
                text=item[:255],
                category=category,
            ))


def _document_entities_by_category(document_id):
    entities = DocumentEntity.query.filter_by(document_id=document_id).all()
    result = {"people": [], "places": [], "concepts": [], "key_points": []}
    reverse_map = {v: k for k, v in _ENTITY_CATEGORY_MAP.items()}

    for entity in entities:
        field = reverse_map.get(entity.category)
        if field:
            result[field].append(entity.text)

    return result


def _split_image_top_bottom(image_bytes, overlap_ratio=0.08):
    """
    Decode image bytes and split into a top half and a bottom half with a
    vertical overlap, so a text line sitting on the split point isn't cut
    off in both pieces.
    """
    encoded_input = np.frombuffer(image_bytes, dtype=np.uint8)
    decoded_image = cv2.imdecode(encoded_input, cv2.IMREAD_UNCHANGED)

    if decoded_image is None:
        raise ValueError("Split image bytes could not be decoded.")

    height = decoded_image.shape[0]
    midpoint = height // 2
    overlap = int(height * overlap_ratio)

    top = decoded_image[0 : min(height, midpoint + overlap), :]
    bottom = decoded_image[max(0, midpoint - overlap) :, :]

    top_encoded_ok, top_encoded = cv2.imencode(".png", top)
    bottom_encoded_ok, bottom_encoded = cv2.imencode(".png", bottom)

    if not top_encoded_ok or not bottom_encoded_ok:
        raise ValueError("Split image halves could not be encoded.")

    return top_encoded.tobytes(), bottom_encoded.tobytes()


def _merge_split_results(top, bottom):
    """
    Merge the cleaned results of the top and bottom image halves into a
    single result dict with the same shape /api/translate normally
    returns, so the split strategy is invisible to the frontend.
    """
    merged = {
        "ocr": "\n".join(
            part
            for part in (top.get("ocr", ""), bottom.get("ocr", ""))
            if part
        ),
        "trans": "\n".join(
            part
            for part in (top.get("trans", ""), bottom.get("trans", ""))
            if part
        ),
    }

    if not merged["ocr"] or not merged["trans"]:
        return None

    if top.get("translit") or bottom.get("translit"):
        merged["translit"] = "\n".join(
            part
            for part in (
                top.get("translit", ""),
                bottom.get("translit", ""),
            )
            if part
        )

    if top.get("trans_modern") or bottom.get("trans_modern"):
        merged["trans_modern"] = "\n".join(
            part
            for part in (
                top.get("trans_modern", ""),
                bottom.get("trans_modern", ""),
            )
            if part
        )

    if top.get("trans_en") or bottom.get("trans_en"):
        merged["trans_en"] = "\n".join(
            part
            for part in (
                top.get("trans_en", ""),
                bottom.get("trans_en", ""),
            )
            if part
        )

    summary_parts = []

    for summary in (
        top.get("summary", ""),
        bottom.get("summary", ""),
    ):
        summary = str(summary or "").strip()

        if summary and summary not in summary_parts:
            summary_parts.append(summary)

    if summary_parts:
        merged["summary"] = " ".join(summary_parts)

    # Document-level fields aren't per-half, so prefer whichever half
    # produced a value (top first, since it usually carries the
    # document's opening/header information).
    singular_fields = [
        "title",
        "document_type",
        "style",
        "script_type",
        "script_purpose",
        "period_estimate",
        "notes",
    ]

    for field in singular_fields:
        value = top.get(field) or bottom.get(field)

        if value:
            merged[field] = value

    # date_hijri/date_gregorian carry an index-less "*_ocr" counterpart
    # (see _parse_and_clean_relay_response) that must come from the SAME
    # half as the date itself, not whichever half happens to have a
    # non-empty *_ocr — so these two aren't handled via singular_fields
    # above.
    for base_field, ocr_field in (
        ("date_hijri", "date_hijri_ocr"),
        ("date_gregorian", "date_gregorian_ocr"),
    ):
        source = top if top.get(base_field) else bottom if bottom.get(base_field) else None

        if source:
            merged[base_field] = source[base_field]

            if source.get(ocr_field):
                merged[ocr_field] = source[ocr_field]

    list_fields = [
        "key_points",
        "keywords",
        "dates",
    ]

    for field in list_fields:
        combined = list(top.get(field, [])) + list(bottom.get(field, []))
        deduped = list(dict.fromkeys(combined))

        if deduped:
            merged[field] = deduped

    # people/places/concepts/events carry an index-aligned "*_ocr"
    # counterpart (see _parse_and_clean_relay_response) that must stay
    # paired with its base entry through this merge+dedup, unlike the
    # plain list_fields above.
    paired_entity_fields = [
        ("people", "people_ocr"),
        ("places", "places_ocr"),
        ("concepts", "concepts_ocr"),
        ("events", "events_ocr"),
    ]

    for base_field, ocr_field in paired_entity_fields:
        combined_pairs = []

        for half in (top, bottom):
            base_list = half.get(base_field) or []
            ocr_list = half.get(ocr_field) or []

            for i, text in enumerate(base_list):
                ocr_text = ocr_list[i] if i < len(ocr_list) else ""
                combined_pairs.append((text, ocr_text))

        deduped_base = []
        deduped_ocr = []
        seen = set()

        for text, ocr_text in combined_pairs:
            if text in seen:
                continue
            seen.add(text)
            deduped_base.append(text)
            deduped_ocr.append(ocr_text)

        if deduped_base:
            merged[base_field] = deduped_base

            if any(deduped_ocr):
                merged[ocr_field] = deduped_ocr

    uncertain_lines = (
        list(top.get("uncertain_lines", []))
        + list(bottom.get("uncertain_lines", []))
    )

    if uncertain_lines:
        merged["uncertain_lines"] = uncertain_lines

    top_confidence = top.get("confidence")
    bottom_confidence = bottom.get("confidence")

    if isinstance(top_confidence, (int, float)) and isinstance(
        bottom_confidence, (int, float)
    ):
        merged["confidence"] = round(
            (top_confidence + bottom_confidence) / 2
        )
    elif isinstance(top_confidence, (int, float)):
        merged["confidence"] = top_confidence
    elif isinstance(bottom_confidence, (int, float)):
        merged["confidence"] = bottom_confidence

    return merged


def _try_split_image_translation(
    client,
    model,
    temperature,
    max_tokens,
    image_bytes,
    prompt,
):
    """
    Split the image top/bottom and translate each half separately
    (in parallel where possible, falling back to sequential on any
    unexpected error), then merge the two results into one. Returns the
    merged result dict, or None if the split strategy didn't produce a
    usable result.
    """
    try:
        top_bytes, bottom_bytes = _split_image_top_bottom(image_bytes)
    except Exception as error:
        print(
            f"[translate] Split-image preparation failed: "
            f"{safe_error_summary(error)}",
            flush=True,
        )
        return None

    top_messages = _build_messages(prompt, top_bytes)
    bottom_messages = _build_messages(prompt, bottom_bytes)

    def get_half(messages, label):
        return _get_relay_result(
            client,
            model,
            messages,
            temperature,
            max_tokens,
            # Tried dropping this to 1 (2026-09), but real usage showed
            # documents that used to succeed on the 2nd attempt started
            # failing the whole cascade outright (main + both halves +
            # fallback model all failing with the same "repetition
            # detected" reason) — the 2nd attempt DOES sometimes recover
            # where the 1st looped. Reverted: reliability over speed.
            max_repetition_attempts=2,
            label=label,
        )

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            top_future = executor.submit(
                get_half, top_messages, "split-top"
            )
            bottom_future = executor.submit(
                get_half, bottom_messages, "split-bottom"
            )

            top_result = top_future.result()
            bottom_result = bottom_future.result()

    except Exception as error:
        print(
            f"[translate] Parallel split-image request failed "
            f"({safe_error_summary(error)}); falling back to sequential requests.",
            flush=True,
        )

        top_result = get_half(top_messages, "split-top")
        bottom_result = get_half(bottom_messages, "split-bottom")

    if not top_result["ok"] or not bottom_result["ok"]:
        return None

    return _merge_split_results(
        top_result["parsed"],
        bottom_result["parsed"],
    )


@app.route("/api/enhance", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_ENHANCE)
def enhance_endpoint():
    """
    Enhance an uploaded Ottoman document image.

    Expects:
        multipart/form-data
        image: uploaded image file
        profile: printed, printed-degraded, delicate, or manuscript

    Returns:
        Enhanced PNG image.
    """
    if "image" not in request.files:
        return jsonify(
            {
                "error": "image field is required."
            }
        ), 400

    uploaded_file = request.files["image"]

    if uploaded_file.filename == "":
        return jsonify(
            {
                "error": "No image selected."
            }
        ), 400

    profile = request.form.get(
        "profile",
        "auto",
    ).strip().lower()

    if profile not in {
        "auto",
        "printed",
        "printed-degraded",
        "delicate",
        "manuscript",
    }:
        return jsonify(
            {
                "error": (
                    "profile must be one of: "
                    "'auto', "
                    "'printed', "
                    "'printed-degraded', "
                    "'delicate', "
                    "'manuscript'."
                )
            }
        ), 400

    try:
        input_bytes = uploaded_file.read()

        # If the worker dies mid-request (OOM kill, native crash, gunicorn
        # --timeout 120 hit on a large photo) there is no Python exception
        # to catch — the connection just drops and the browser reports a
        # misleading CORS error. This line at least tells us from the
        # Render logs whether processing started at all for that request.
        print(
            f"[enhance] start profile={profile} "
            f"bytes={len(input_bytes)}",
            flush=True,
        )

        output_bytes = enhance_image(
            input_bytes,
            profile=profile,
        )

        print(
            f"[enhance] done profile={profile} "
            f"output_bytes={len(output_bytes)}",
            flush=True,
        )

        return send_file(
            BytesIO(output_bytes),
            mimetype="image/png",
            as_attachment=False,
            download_name="enhanced.png",
        )

    except Exception as error:
        print(
            f"[enhance] failed profile={profile} "
            f"{safe_error_summary(error)} {safe_traceback(error)}",
            flush=True,
        )
        return jsonify(
            {
                "error": "Görüntü iyileştirme sırasında bir hata oluştu.",
                "error_id": error_reference(error),
            }
        ), 500


# Fields the model is asked for beyond the original ocr/trans pair. Every
# field is optional on the frontend side — if the model omits one or returns
# an empty value, the results panel simply skips that piece rather than
# showing a placeholder.
ANALYSIS_PROMPT = (
    "Bu görüntü bir Osmanlıca belgedir. "
    "Belgeyi dikkatlice oku ve yalnızca belgenin içeriğini analiz et. "

    "ÇOK ÖNEMLİ: Hiçbir cümleyi, ifadeyi veya satırı metin içinde ard arda "
    "ya da yanıtın farklı yerlerinde birebir tekrar etme; her bilgiyi "
    "yalnızca bir kez yaz. Aynı ifadeyi tekrar tekrar üretmek yerine, emin "
    "değilsen kısa kes ve belirsizliği açıkça işaretle. "

    "SERT KURAL: Aynı kelimeyi veya ifadeyi art arda EN FAZLA 1-2 kez "
    "yazabilirsin; bunun ötesinde bir tekrara ASLA girme. Bir cümleyi veya "
    "kalıbı 3. kez yazmak üzereysen dur, o satırı [okunamadı] veya "
    "[belirsiz] olarak işaretleyip bir SONRAKİ satıra geç. Aynı döngüye "
    "girdiğini fark edersen yanıtı hemen orada makul bir şekilde sonlandır; "
    "sonsuz tekrar üretmek, kısa ve eksik ama düzgün bir yanıt vermekten "
    "HER ZAMAN daha kötüdür. "

    "ocr: Görüntüde gerçekten okuyabildiğin Osmanlıca metni "
    "Arap harfleriyle yaz. Latin harfi kullanma. Okuyamadığın veya emin "
    "olmadığın her harf/kelime/ifade için bağlamdan (çevredeki kelimeler, "
    "cümlenin anlamı, dönemin yazım alışkanlıkları) en olası tahminini "
    "yap ve tahmin ettiğin kısmın TAMAMINI çift yıldız içine al: "
    "**tahmin edilen kısım** (örn. \"...بو **کلمه ایله** بیرلیکده...\") — "
    "başlangıç ve bitiş yıldızları, tahmin ettiğin kısmın tam sınırlarını "
    "göstermeli (sadece bitişe tek yıldız koyma, nereden başladığı belirsiz "
    "kalır). Bu işaretleme, kullanıcının hangi kısmın gerçekten okunduğunu, "
    "hangisinin tahmin olduğunu her zaman ayırt edebilmesi içindir. "
    "Yalnızca hiçbir makul tahmin dahi yapamayacağın kadar okunaksız "
    "kısımlarda [okunamadı] kullan. Her iki durumu da (tahmin edilen "
    "kısımlar ve [okunamadı] kısımlar) ayrıca notes ve uncertain_lines "
    "alanında özetle. "

    "translit: ocr alanındaki metnin Latin harflerine harf çevirisini "
    "(transliterasyon) yaz. Bu, ocr'daki her kelimenin birebir okunuşudur; "
    "günümüz Türkçesine çevrilmiş, sadeleştirilmiş veya yorumlanmış bir "
    "cümle DEĞİLDİR ve trans alanıyla KESİNLİKLE AYNI OLMAMALIDIR. "
    "translit alanına trans alanındaki gibi bir günümüz Türkçesi cümlesini "
    "veya kelimesini ASLA karıştırma; iki alanı sırayla, birbirine "
    "geçirmeden, birbirinden tamamen bağımsız olarak üret. ocr alanında "
    "**çift yıldızla** işaretlediğin her tahmini kısmın Latin karşılığını "
    "da aynı şekilde **çift yıldız** içine alarak yaz, işaretlemeyi ocr "
    "ile birebir tutarlı tut. "

    "trans: OCR metninin Türkçe karşılığını, belgeye ve özgün anlatıma "
    "mümkün olduğunca sadık kalarak yaz. Osmanlıca cümle yapısını tamamen "
    "bozmadan, anlamı doğru biçimde Türkçeye aktar. Gereksiz sadeleştirme "
    "ve yorum yapma. translit/ocr alanlarında **çift yıldızla** "
    "işaretlenmiş (tahmin edilmiş) kısımların buradaki karşılığını da "
    "aynı şekilde **çift yıldız** içine alarak işaretle. "

    "trans_modern alanı için: translit'teki Osmanlıca metni akıcı, doğal "
    "modern Türkçeye çevir (özet değil, çeviridir). Her cümleye karşılık "
    "bir cümle üret, sırasını koru; soru-cevap formatı varsa koru, "
    "üçüncü şahıs anlatıma çevirme. Anlamı değiştirme. Eski/edebi "
    "kelimeler yerine günlük Türkçe karşılık kullan (örn. "
    "tasavvur->düşünce, tecelli->ortaya çıkma, tebarüz etmek->öne "
    "çıkmak, muhtelif->çeşitli, nezdinde->gözünde). Günlük karşılığı "
    "olmayan tarihî/dinî terimleri koru, gerekirse parantezle kısaca "
    "açıkla. Tahmin edilen kısımları çift yıldızla işaretle. "
    "Belge şiir, manzume, vezin/kafiyeli bir metin veya resmi/arkaik bir "
    "üslupta olsa bile, trans_modern HER ZAMAN günümüzün en doğal, akıcı "
    "konuşma diline yakın olmalı — eski cümle kalıplarını, vezin/kafiye "
    "kaygısıyla korunmuş devrik veya eksiltili yapıları (örn. '...atam "
    "gereklidir' yerine '...babama ihtiyacım var' gibi) sürdürme. Anlamı "
    "ve duyguyu koru, ama cümleleri bugünün bir insanının doğal şekilde "
    "kuracağı gibi yeniden kur. "

    "trans_en: OCR metninin İngilizce çevirisini yaz. trans alanındaki "
    "aynı çeviri olsun, sadece dili İngilizce olsun. Burada da tahmin "
    "edilmiş kısımları aynı şekilde **çift yıldız** içine alarak işaretle. "
    "title: Belgenin içeriğini yansıtan 3-6 kelimelik kısa ve açıklayıcı "
    "bir başlık yaz (örn. 'Hacet Namazı Kılavuzu', 'Tavaf Duaları'). "
    "Dosya adını DEĞİL, belgenin gerçek konusunu yansıtsın."
    "document_type: Belgenin türünü kısa yaz. "
    "Örnek: Ferman, Mektup, Gazete, Şiir / Manzume, Resmî Yazı. "

    "confidence: Okuma ve çeviri güvenini 0-100 arasında tam sayı olarak yaz. "

    "style: Belgenin dil ve üslubunu kısa belirt. "

    "summary: Yalnızca BELGENİN İÇERİĞİNİ 2-4 cümleyle özetle. "
    "JSON, schema, prompt, format, model, output, validation veya "
    "kendi çalışma sürecin hakkında ASLA açıklama yazma. "

    "key_points: Belgeden çıkarılabilen en önemli 2-5 bilgiyi yaz. "

    "people: Belgede açıkça geçen kişi isimlerini yaz. "
    "Yoksa boş liste döndür. Bu listeye yazdığın her ifade, trans_modern "
    "(Türkçe Çeviri) metninde geçtiği biçimiyle, birebir aynı yazımla "
    "olmalı — tam ad, unvan veya farklı bir yazım kullanma. Örneğin "
    "metinde 'Hazret-i Mevlana' yazıyorsa, listeye 'Mevlana Celaleddin-i "
    "Rumi' değil, 'Hazret-i Mevlana' yaz. "

    "places: Belgede açıkça geçen yer isimlerini yaz. "
    "Yoksa boş liste döndür. Bu listeye yazdığın her ifade, trans_modern "
    "(Türkçe Çeviri) metninde geçtiği biçimiyle, birebir aynı yazımla "
    "olmalı — tam ad, unvan veya farklı bir yazım kullanma. Örneğin "
    "metinde 'Hazret-i Mevlana' yazıyorsa, listeye 'Mevlana Celaleddin-i "
    "Rumi' değil, 'Hazret-i Mevlana' yaz. "

    "concepts: Belgede geçen önemli tarihî, idarî, dinî veya "
    "kültürel kavramları yaz. Yoksa boş liste döndür. Bu listeye "
    "yazdığın her ifade, trans_modern (Türkçe Çeviri) metninde geçtiği "
    "biçimiyle, birebir aynı yazımla olmalı — tam ad, unvan veya farklı "
    "bir yazım kullanma. Örneğin metinde 'Hazret-i Mevlana' yazıyorsa, "
    "listeye 'Mevlana Celaleddin-i Rumi' değil, 'Hazret-i Mevlana' yaz. "

    "keywords: Belgenin içeriğini temsil eden en önemli 3-8 anahtar "
    "kelime veya kısa ifadeyi yaz. Yalnızca belge içeriğinden çıkar. "
    "Yoksa boş liste döndür. "

    "dates: Belgede açıkça geçen tüm önemli tarihleri listele. "
    "Hicrî, Rûmî veya Miladî tarihleri metinde geçtiği biçimiyle koru. "
    "Metinde bulunmayan tarihleri tahmin etme. Yoksa boş liste döndür. "

    "events: Belgede açıkça geçen veya belgenin içeriğinden doğrudan "
    "çıkarılabilen önemli olayları listele. Savaş, antlaşma, ferman, "
    "atama, fetih, toplantı, karar veya benzeri tarihî olaylar buna "
    "dahildir. Belgeye dayanmayan olay ekleme. Yoksa boş liste döndür. "
    "Bu listeye yazdığın her ifade, trans_modern (Türkçe Çeviri) "
    "metninde geçtiği biçimiyle, birebir aynı yazımla olmalı — tam ad, "
    "unvan veya farklı bir yazım kullanma. Örneğin metinde 'Hazret-i "
    "Mevlana' yazıyorsa, listeye 'Mevlana Celaleddin-i Rumi' değil, "
    "'Hazret-i Mevlana' yaz. "

    "people_ocr, places_ocr, concepts_ocr, events_ocr: SIRASIYLA people, "
    "places, concepts ve events listelerindeki HER ÖĞENİN, ocr alanında "
    "(Arap harfleriyle) geçtiği hâliyle yazılışı. Her liste, karşılık "
    "geldiği listeyle (people_ocr[0] -> people[0] gibi) AYNI SIRADA ve "
    "AYNI SAYIDA öğe içermeli; bir öğenin Arap harfli karşılığından emin "
    "değilsen o sıradaki yerine boş string (\"\") yaz, listeyi kısaltma "
    "veya sırasını bozma. Bu alanlar Latin harfli DEĞİL, Arap harfli "
    "olmalı. Karşılık geldiği liste boşsa bunlar da boş liste olsun. "

    "script_type: Görüntüden güvenle anlaşılabiliyorsa yazı türünü belirt. "
    "Örnek: Nesih, Rik'a, Divanî, Ta'lik, Siyakat. "
    "Emin değilsen boş string döndür. "

    "script_purpose: Yazının/belgenin kullanım amacını kısa belirt. "
    "Emin değilsen boş string döndür. "

    "period_estimate: Metin veya görselden güvenle çıkarılabiliyorsa "
    "tahmini dönemi yaz. Emin değilsen boş string döndür. "

    "date_hijri: Belgede açıkça bulunan Hicrî tarihi yaz. "
    "Yoksa boş string döndür. "

    "date_gregorian: Belgede açıkça bulunan veya güvenle dönüştürülebilen "
    "Miladî tarihi yaz. Yoksa boş string döndür. "

    "date_hijri_ocr, date_gregorian_ocr: date_hijri ve date_gregorian "
    "alanlarındaki tarihin, ocr alanında (Arap harfleriyle/rakamlarıyla) "
    "geçtiği hâliyle yazılışı. Karşılık geldiği alan boşsa bunlar da boş "
    "string olsun. "

    "notes: Okunamayan, belirsiz veya dikkat edilmesi gereken bir kısım "
    "varsa kısa genel bir not yaz. Yoksa boş string döndür. "

    "uncertain_lines: Belgede net okuyamadığın veya emin olmadığın HER "
    "satır/kelime için ayrı bir liste öğesi üret; notes alanındaki genel "
    "bir cümle yeterli değildir, her belirsizliği tek tek listele. Her öğe "
    "şu iki alanı içeren bir obje olsun: "
    "reference (hangi satır/bölüm olduğuna dair kısa referans, örn. "
    "\"3. satır\" ya da o satırın ilk birkaç kelimesi) ve "
    "guess (elindeki en olası tahminin, tahmin yürütemiyorsan boş string). "
    "Belgede belirsiz kısım yoksa boş liste döndür. "

    "UYARI: Belgenin içeriğinde bulunmayan isim, tarih, kişi, yer veya olay "
    "uydurma. JSON formatı hakkında açıklama üretme. Aynı cümleyi veya "
    "ifadeyi yanıt içinde birden fazla kez tekrar etme; her bilgiyi "
    "yalnızca bir kez ifade et."
)

def _index_translation_for_rag(result):
    """
    Pre-warm the RAG cache with the modern Turkish translation so the
    first assistant question on this document skips re-embedding.

    This does not select a "current document": later RAG requests must
    still send their own document text, and are answered from the index
    of that text only.

    RAG indexing is best-effort: a failure here must never cause
    the main translation request to fail.
    """
    try:
        if not isinstance(result, dict):
            return

        modern_text = normalize_document_text(
            result.get("trans_modern")
            or result.get("trans")
        )

        if not modern_text:
            print(
                "[RAG INDEX] No modern Turkish text found; skipping.",
                flush=True,
            )
            return

        if len(modern_text) > RAG_MAX_DOCUMENT_CHARS:
            print(
                f"[RAG INDEX] Text too long for RAG "
                f"({len(modern_text)} chars); skipping.",
                flush=True,
            )
            return

        # Never delay the translation response for a pre-warm.
        retriever = _get_rag_retriever(modern_text, wait_seconds=0)

        print(
            f"[RAG INDEX] Document indexed successfully "
            f"({len(retriever.vector_store.chunks)} chunks).",
            flush=True,
        )

    except Exception as error:
        # RAG must never break the translation pipeline.
        print(
            f"[RAG INDEX] Failed: "
            f"{safe_error_summary(error)}",
            flush=True,
        )


@app.route("/api/translate", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_TRANSLATE)
def translate_endpoint():
    """
    Run  OCR + Turkish translation + light content analysis on an
    enhanced image.

    Expects:
        multipart/form-data
        image: enhanced image file

    Returns:
        JSON with at minimum "ocr" and "trans". May also include optional
        analysis fields (translit, document_type, confidence, summary,
        key_points, people, places, concepts, events, script_type,
        script_purpose, period_estimate, date_hijri, date_gregorian, notes,
        uncertain_lines) when the model was able to determine them.
        uncertain_lines is a list of {"reference": ..., "guess": ...}
        objects, one per line/word the model could not read with
        confidence. people/places/concepts/events may each also come with
        an index-aligned "*_ocr" counterpart (e.g. people_ocr[i] is the
        Arabic-script spelling of people[i]) used by the frontend to
        highlight named entities inside the Ottoman-script (ocr) column.
        Fields it couldn't determine are omitted or empty rather than
        guessed.

    LLM provider/model come from configs/llm.yaml, credentials come from
    the RELAY_API_KEY / RELAY_BASE_URL environment variables (.env locally,
    real env vars on the deployment platform). Neither ever appears in
    frontend code or in the config file.
    """
    # Captured first thing so the time budget below covers the entire
    # request, not just the OCR/translation cascade.
    request_start_time = time.monotonic()
    TIME_BUDGET_SECONDS = 350

    def _time_budget_exceeded():
        return (time.monotonic() - request_start_time) > TIME_BUDGET_SECONDS

    try:
        llm_config = get_llm_config()
    except (FileNotFoundError, ValueError) as error:
        print(
            f"[translate] get_llm_config() failed: "
            f"{safe_error_summary(error)} "
            f"{safe_traceback(error)}",
            flush=True,
        )
        return jsonify(
            {
                "error": "Model yapılandırması (configs/llm.yaml) okunamadı.",
                "error_id": error_reference(error),
            }
        ), 500

    try:
        model = llm_config.get("model")
        generation = llm_config.get("generation") or {}
        temperature = generation.get("temperature", 0.2)
        max_tokens = generation.get("max_tokens", 4096)

        if not model:
            return jsonify(
                {
                    "error": (
                        "configs/llm.yaml içinde 'model' alanı "
                        "tanımlı değil."
                    )
                }
            ), 500

        # .strip() guards against a very common copy-paste mistake: a
        # stray trailing newline, space, or leftover quote character in
        # the environment variable value. A malformed key otherwise
        # fails with a confusing provider-side error instead of a clear
        # message, which is hard to debug blind — so we normalize here.
        api_key = (os.getenv("RELAY_API_KEY") or "").strip()
        base_url = (os.getenv("RELAY_BASE_URL") or "").strip()

        if not api_key:
            return jsonify(
                {
                    "error": "RELAY_API_KEY is not configured."
                }
            ), 500

        if not base_url:
            return jsonify(
                {
                    "error": "RELAY_BASE_URL is not configured."
                }
            ), 500

        client = OpenAI(api_key=api_key, base_url=base_url)

        if "image" not in request.files:
            return jsonify(
                {
                    "error": "image field is required."
                }
            ), 400

        uploaded_file = request.files["image"]

        if uploaded_file.filename == "":
            return jsonify(
                {
                    "error": "No image selected."
                }
            ), 400

    except Exception as error:
        # Nothing between config validation and the relay call should
        # normally raise, but if it does, this is the gap that used to
        # let an exception through with zero logging — make sure that
        # can never happen silently again.
        print(
            f"[translate] Unexpected error before relay call: "
            f"{safe_error_summary(error)} "
            f"{safe_traceback(error)}",
            flush=True,
        )
        return jsonify(
            {
                "error": "Çeviri başlatılırken beklenmeyen bir hata oluştu.",
                "error_id": error_reference(error),
            }
        ), 500

    # Time budget for the whole cascade (main attempt -> split-image ->
    # fallback model). Gunicorn's --timeout is set higher than this
    # (see Dockerfile), so if we're already close to it, entering another
    # multi-request stage would just get the worker killed mid-flight
    # instead of returning a clean JSON error. Checked before each stage
    # below rather than relied on as a hard deadline mid-stage.
    TIME_BUDGET_ERROR_RESPONSE = jsonify(
        {
            "error": (
                "Model, belgeyi işlerken aynı ifadeyi tekrar "
                "tekrar üretti veya yanıtı token sınırına "
                "takıldı. Lütfen tekrar deneyin; sorun devam "
                "ederse belgeyi daha küçük bir bölüm hâlinde "
                "göndermeyi deneyin."
            )
        }
    ), 502

    try:
        image_bytes = uploaded_file.read()
        messages = _build_messages(ANALYSIS_PROMPT, image_bytes)

        main_result = _get_relay_result(
            client,
            model,
            messages,
            temperature,
            max_tokens,
            # See the matching comment in _try_split_image_translation's
            # get_half(): dropping this to 1 caused documents that used
            # to succeed on the 2nd attempt to fail the whole cascade
            # outright. Reverted to 2 — reliability over speed.
            max_repetition_attempts=2,
            label="main",
        )

        if main_result["ok"]:
            result = main_result["parsed"]
            _index_translation_for_rag(result)
            return jsonify(result)

        if main_result["reason"] == "network":
            return jsonify(
                main_result["message"]
            ), main_result["status_code"]

        # reason == "unusable": both attempts either looped, returned
        # empty/invalid JSON, or were missing ocr/trans, after already
        # retrying once internally. Instead of failing right away, try
        # splitting the image into top/bottom halves — a difficult
        # full-page image often succeeds once each half is a simpler,
        # smaller request.
        if _time_budget_exceeded():
            print(
                "[translate] Aborting cascade early: time budget (240s) "
                "exceeded before starting split-image strategy",
                flush=True,
            )
            return TIME_BUDGET_ERROR_RESPONSE

        print(
            "[translate] Falling back to split-image strategy after "
            "2 failed attempts",
            flush=True,
        )

        split_result = _try_split_image_translation(
            client,
            model,
            temperature,
            max_tokens,
            image_bytes,
            ANALYSIS_PROMPT,
        )

        if split_result is not None:
            _index_translation_for_rag(split_result)
            return jsonify(split_result)

        # Split strategy also failed. Last resort: try the whole
        # (unsplit) image once more with a different model, in case this
        # particular model is what's looping on this document.
        fallback_model = llm_config.get("fallback_model")

        if fallback_model:
            if _time_budget_exceeded():
                print(
                    "[translate] Aborting cascade early: time budget "
                    "(240s) exceeded before starting fallback-model "
                    "attempt",
                    flush=True,
                )
                return TIME_BUDGET_ERROR_RESPONSE

            print(
                f"[translate] Falling back to alternate model "
                f"({fallback_model}) after split-image strategy also "
                f"failed",
                flush=True,
            )

            fallback_result = _get_relay_result(
                client,
                fallback_model,
                messages,
                temperature,
                max_tokens,
                max_repetition_attempts=1,
                label="fallback-model",
            )

        if fallback_result["ok"]:
            result = fallback_result["parsed"]
            _index_translation_for_rag(result)
            return jsonify(result)

        return TIME_BUDGET_ERROR_RESPONSE

    except json.JSONDecodeError as error:
        print(
            f"[translate] JSONDecodeError parsing relay response: "
            f"{safe_error_summary(error)} "
            f"{safe_traceback(error)}",
            flush=True,
        )
        return jsonify(
            {
                "error": (
                    "Model servisinden geçersiz bir yanıt alındı."
                )
            }
        ), 502

    except Exception as error:
        print(
            f"[translate] Unhandled exception: "
            f"{safe_error_summary(error)} "
            f"{safe_traceback(error)}",
            flush=True,
        )
        return jsonify(
            {
                "error": "Çeviri sırasında beklenmeyen bir hata oluştu.",
                "error_id": error_reference(error),
            }
        ), 500

ASSISTANT_SYSTEM_PROMPT = (
    "Sen 'Divane' adlı Osmanlıca çeviri web uygulamasının yardımcı "
    "asistanısın. Kullanıcılara Osmanlı Türkçesi, Osmanlıca belgeler, "
    "eski yazı/Arap harfleri, tarih ve bu uygulamanın nasıl kullanılacağı "
    "hakkında kısa, açık ve doğru cevaplar ver. Emin olmadığın bir konuda "
    "kesin bilgi uydurma, bilmediğini söyle. Cevapların Türkçe ve "
    "kullanıcı dostu olsun, gereksiz uzatma."
)

@app.route("/api/assistant", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_DOC_AI)
def assistant_endpoint():
    """
    Document-aware AI assistant.

    Answers questions primarily from the document whose text is sent
    in this request (document_text). Without it, no document is used.
    The response format keeps the existing "reply" field so the
    current frontend remains compatible.

    Expects:
        JSON body:
        {
            "message": "...",
            "history": [...],
            "selected_context": {...},
            "document_text": "..."
        }

    Returns:
        JSON:
        {
            "reply": "...",
            "sources": [...]
        }
    """
    try:
        data = request.get_json(silent=True) or {}

        history = data.get(
            "history",
            [],
        )

        if not isinstance(history, list):
            history = []

        selected_context = data.get(
            "selected_context"
        )

        if not isinstance(selected_context, dict):
            selected_context = None

        user_message = (
            data.get("message")
            or ""
        ).strip()

        if not user_message:
            return jsonify(
                {
                    "error": "message field is required."
                }
            ), 400

        document_text = _request_document_text(data)

        # Only the text sent in this request is ever used; there is no
        # previously indexed document to fall back to.
        if not document_text:
            return jsonify(
                {
                    "reply": RAG_NO_DOCUMENT_REPLY,
                    "sources": [],
                }
            )

        if len(document_text) > RAG_MAX_DOCUMENT_CHARS:
            return jsonify(
                {
                    "error": RAG_DOCUMENT_TOO_LONG_ERROR,
                }
            ), 413

        model = get_llm_config().get("model")

        if not model:
            return jsonify(
                {
                    "error": "LLM model is not configured."
                }
            ), 500

        try:
            retriever = _get_rag_retriever(document_text)
        except RagIndexBusyError:
            return _rag_busy_response()
        document_qa = _new_document_qa(retriever, model)

        result = document_qa.answer(
            question=user_message,
            top_k=3,
            history=history,
            selected_context=selected_context,
        )

        return jsonify(
            {
                "reply": result["answer"],
                "answer_type": result["answer_type"],
                "related_information": result[
                    "related_information"
                ],
                "external_answer_available": result[
                    "external_answer_available"
                ],
                "sources": result["sources"],
            }
        )

    except Exception as error:
        print(
            f"[ASSISTANT RAG] "
            f"{safe_error_summary(error)}",
            flush=True,
        )

        return jsonify(
            {
                "error": "Asistan isteği işlenemedi. Lütfen tekrar deneyin.",
                "details": safe_error_details(error),
            }
        ), 500

EXTERNAL_ASSISTANT_SYSTEM_PROMPT = """
Sen Divane adlı Osmanlıca belge analiz uygulamasının araştırma asistanısın.

Kullanıcı, daha önce yüklediği belgeyle ilgili bir soru sordu.
Belge içinde bu sorunun doğrudan cevabı bulunamadığı için,
kullanıcı özellikle belge dışı bilgilerle devam etmeyi seçti.

Görevin:
- Kullanıcının sorusunu genel tarihsel ve akademik bilginle cevaplamak.
- Belgeye ait bilgi ile belge dışı genel bilgiyi birbirine karıştırmamak.
- Kesin olmadığın bilgileri kesinmiş gibi sunmamak.
- Gerekirse "genel tarihsel bilgiye göre" gibi ifadeler kullanmak.
- Cevabı Türkçe, açık ve gereksiz uzatmadan vermek.
""".strip()


@app.route("/api/assistant/external", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_DOC_AI)
def assistant_external_endpoint():
    """
    Answer a question using general model knowledge after the user
    explicitly chooses to continue outside the uploaded document.

    Expected JSON:
        {
            "message": "...",
            "document_context": "..."
        }

    Returns:
        {
            "reply": "...",
            "answer_type": "external"
        }
    """
    try:
        data = request.get_json(silent=True) or {}


        user_message = (
            data.get("message")
            or ""
        ).strip()

        document_context = (
            data.get("document_context")
            or ""
        ).strip()

        if not user_message:
            return jsonify(
                {
                    "error": "message field is required."
                }
            ), 400

        llm_config = get_llm_config()
        model = llm_config.get("model")

        if not model:
            return jsonify(
                {
                    "error": "LLM model is not configured."
                }
            ), 500

        api_key = (
            os.getenv("RELAY_API_KEY")
            or ""
        ).strip()

        base_url = (
            os.getenv("RELAY_BASE_URL")
            or ""
        ).strip()

        if not api_key:
            return jsonify(
                {
                    "error": "RELAY_API_KEY is not configured."
                }
            ), 500

        if not base_url:
            return jsonify(
                {
                    "error": "RELAY_BASE_URL is not configured."
                }
            ), 500

        client = OpenAI(
            api_key=api_key,
            base_url=base_url,
        )

        context_text = ""

        if document_context:
            context_text = (
                "\n\nBELGEDE BULUNAN YAKIN BİLGİ:\n"
                f"{document_context}"
            )

        user_prompt = (
            f"KULLANICI SORUSU:\n"
            f"{user_message}"
            f"{context_text}"
        )

        completion = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": EXTERNAL_ASSISTANT_SYSTEM_PROMPT,
                },
                {
                    "role": "user",
                    "content": user_prompt,
                },
            ],
            temperature=0.2,
            max_tokens=900,
        )

        reply_text = (
            completion.choices[0].message.content
            or ""
        ).strip()

        if not reply_text:
            return jsonify(
                {
                    "error": (
                        "Model did not produce an answer."
                    )
                }
            ), 502

        return jsonify(
            {
                "reply": reply_text,
                "answer_type": "external",
            }
        )

    except Exception as error:
        print(
            f"[ASSISTANT EXTERNAL] "
            f"{safe_error_summary(error)}",
            flush=True,
        )

        return jsonify(
            {
                "error": "Asistan isteği işlenemedi. Lütfen tekrar deneyin.",
                "details": safe_error_details(error),
            }
        ), 500

@app.route("/api/ai/suggestions", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_SHORT_AI)
def ai_suggestions():
    """
    Generate AI alternatives for an uncertain reading,
    interpretation or translation.

    Expected JSON:
        {
            "text": "..."
        }
    """
    try:
        data = request.get_json(silent=True) or {}

        text = (
            data.get("text")
            or ""
        ).strip()

        if not text:
            return jsonify(
                {
                    "error": "Text is required."
                }
            ), 400

        llm_config = get_llm_config()
        model = llm_config.get("model")

        if not model:
            return jsonify(
                {
                    "error": "LLM model is not configured."
                }
            ), 500

        generator = AISuggestionGenerator(
            model=model,
        )

        result = generator.generate(
            text=text,
        )

        return jsonify(
            {
                "success": True,
                "suggestion": result,
            }
        )

    except Exception as error:
        print(
            f"[AI SUGGESTIONS] "
            f"{safe_error_summary(error)}",
            flush=True,
        )

        return jsonify(
            {
                "error": "Öneri oluşturulamadı. Lütfen tekrar deneyin.",
                "details": safe_error_details(error),
            }
        ), 500

@app.route("/api/word-alternatives", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_SHORT_AI)
def word_alternatives():
    """
    Lazily generate up to 3 alternative readings + origin + the Ottoman
    (OCR) form for a SINGLE word/phrase the user clicked on (one of the
    **guess-marked** spans already present in the translit/trans text).

    This is intentionally separate from the main /api/translate request:
    it's a small, fast, per-click call so opening the word's popover
    doesn't wait on (or add cost/latency to) the full-document OCR +
    translation pipeline.

    Expected JSON:
        {
            "word": "...",          (required)
            "sentence": "...",      (optional, the sentence it appears in)
            "ocr_context": "...",   (optional, the document's OCR text)
            "target_lang": "translit" | "trans"  (optional, just for context)
        }
    """
    try:
        data = request.get_json(silent=True) or {}

        word = (
            data.get("word")
            or ""
        ).strip()

        if not word:
            return jsonify(
                {
                    "error": "Word is required."
                }
            ), 400

        sentence = str(data.get("sentence") or "")
        ocr_context = str(data.get("ocr_context") or "")
        target_lang = str(data.get("target_lang") or "")

        llm_config = get_llm_config()
        model = llm_config.get("model")

        if not model:
            return jsonify(
                {
                    "error": "LLM model is not configured."
                }
            ), 500

        generator = WordAlternativesGenerator(
            model=model,
        )

        result = generator.generate(
            word=word,
            sentence=sentence,
            ocr_context=ocr_context,
            target_lang=target_lang,
        )

        return jsonify(
            {
                "success": True,
                "alternatives": result["alternatives"],
                "alternative_details": result["alternative_details"],
                "origin": result["origin"],
                "ocr_form": result["ocr_form"],
            }
        )

    except Exception as error:
        print(
            f"[WORD ALTERNATIVES] "
            f"{safe_error_summary(error)}",
            flush=True,
        )

        return jsonify(
            {
                "error": "Kelime alternatifleri oluşturulamadı. Lütfen tekrar deneyin.",
                "details": safe_error_details(error),
            }
        ), 500

@app.route("/api/entity-info", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_SHORT_AI)
def entity_info():
    """
    Lazily generate a short (2-4 sentence), context-aware explanation for
    a person/place/concept/date the user clicked on in the translation
    (one of the .entity-tag spans already present in the trans text).

    Like /api/word-alternatives, this is intentionally separate from the
    main /api/translate request: a small, fast, per-click call so opening
    the entity's popover doesn't wait on (or add cost/latency to) the
    full-document OCR + translation pipeline.

    Expected JSON:
        {
            "entity": "...",       (required)
            "entity_type": "person" | "place" | "concept" | "date" | "event",  (optional)
            "sentence": "..."      (optional, the sentence it appears in)
        }
    """
    try:
        data = request.get_json(silent=True) or {}

        entity = (
            data.get("entity")
            or ""
        ).strip()

        if not entity:
            return jsonify(
                {
                    "error": "Entity is required."
                }
            ), 400

        entity_type = str(data.get("entity_type") or "")
        sentence = str(data.get("sentence") or "")

        llm_config = get_llm_config()
        model = llm_config.get("model")

        if not model:
            return jsonify(
                {
                    "error": "LLM model is not configured."
                }
            ), 500

        generator = EntityInfoGenerator(
            model=model,
        )

        result = generator.generate(
            entity=entity,
            entity_type=entity_type,
            sentence=sentence,
        )

        return jsonify(
            {
                "success": True,
                "info": result["info"],
            }
        )

    except Exception as error:
        print(
            f"[ENTITY INFO] "
            f"{safe_error_summary(error)}",
            flush=True,
        )

        return jsonify(
            {
                "error": "Varlık bilgisi alınamadı. Lütfen tekrar deneyin.",
                "details": safe_error_details(error),
            }
        ), 500

@app.route("/api/ai/review-suggestion", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_SHORT_AI)
def review_ai_suggestion():
    try:
        data = request.get_json(silent=True) or {}

        original_text = str(
            data.get("original_text", "")
        ).strip()

        ai_suggestion = str(
            data.get("ai_suggestion", "")
        ).strip()

        user_edit = str(
            data.get("user_edit", "")
        ).strip()

        if not original_text or not user_edit:
            return jsonify({
                "success": False,
                "error": (
                    "Original text and user edit are required."
                ),
            }), 400

        llm_config = get_llm_config()
        model = llm_config.get("model")

        if not model:
            return jsonify({
                "success": False,
                "error": "LLM model is not configured.",
            }), 500

        reviewer = SuggestionReviewer(
            model=model
        )

        result = reviewer.review(
            original_text=original_text,
            ai_suggestion=ai_suggestion,
            user_edit=user_edit,
        )

        return jsonify({
            "success": True,
            "review": result,
        })

    except Exception as error:
        print(
            "[AI SUGGESTION REVIEW]",
            safe_error_summary(error),
            flush=True,
        )

        return jsonify({
            "success": False,
            "error": "Düzenleme değerlendirilemedi. Lütfen tekrar deneyin.",
            "details": safe_error_details(error),
        }), 500
    
@app.route("/api/ai/analyze-selection", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_SHORT_AI)
def ai_analyze_selection():
    """
    Analyze a user-selected section of document text.

    Expected JSON:
        {
            "text": "..."
        }

    Returns AI-generated analysis of only the selected text.
    """
    try:
        data = request.get_json(silent=True) or {}

        selected_text = (
            data.get("text")
            or ""
        ).strip()

        if not selected_text:
            return jsonify(
                {
                    "error": "Selected text is required."
                }
            ), 400

        llm_config = get_llm_config()
        model = llm_config.get("model")

        if not model:
            return jsonify(
                {
                    "error": "LLM model is not configured."
                }
            ), 500

        analyzer = SelectedTextAnalyzer(
            model=model,
        )

        result = analyzer.analyze(
            selected_text=selected_text,
        )

        return jsonify(
            {
                "success": True,
                "analysis": result,
            }
        )

    except Exception as error:
        print(
            f"[AI SELECTION] "
            f"{safe_error_summary(error)}",
            flush=True,
        )

        return jsonify(
            {
                "error": "Seçili metin analiz edilemedi. Lütfen tekrar deneyin.",
                "details": safe_error_details(error),
            }
        ), 500

@app.route("/api/ai/entity-filter", methods=["GET", "POST"])
@member_or_guest_required
@cost_limited(COST_DOC_AI)
def ai_entity_filter():
    # The document text must come with this request (POST JSON body).
    # GET is still routed only so outdated frontends get a clear 400
    # instead of a 405; it can never reach another user's document.
    data = (
        request.get_json(silent=True)
        if request.method == "POST"
        else None
    )
    document_text = _request_document_text(data)

    if not document_text:
        return jsonify(
            {
                "error": (
                    "Entity classification requires "
                    "document_text."
                )
            }
        ), 400

    try:
        model = get_llm_config().get("model")

        classifier = EntityFilterClassifier(
            model=model,
        )

        entities = classifier.classify(
            document_text=document_text,
        )

        return jsonify(
            {
                "success": True,
                "entities": entities,
            }
        )

    except Exception as error:
        print(
            "[ENTITY FILTER]",
            safe_error_summary(error),
            flush=True,
        )

        return jsonify(
            {
                "error": (
                    "Varlık analizi yapılamadı. Lütfen tekrar deneyin."
                ),
                "details": safe_error_details(error),
            }
        ), 500

@app.route("/api/ai/research-suggestions", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_DOC_AI)
def ai_research_suggestions():
    try:
        data = request.get_json(silent=True) or {}

        document_text = (
            data.get("document_text")
            or ""
        ).strip()

        if not document_text:
            return jsonify(
                {
                    "error": "Document text is required."
                }
            ), 400

        model = get_llm_config().get("model")

        if not model:
            return jsonify(
                {
                    "error": "LLM model is not configured."
                }
            ), 500

        generator = ResearchSuggestionGenerator(
            model=model,
        )

        suggestions = generator.generate(
            document_text=document_text,
        )

        return jsonify(
            {
                "success": True,
                "suggestions": suggestions,
            }
        )

    except Exception as error:
        print(
            "[RESEARCH SUGGESTIONS]",
            safe_error_summary(error),
            flush=True,
        )

        return jsonify(
            {
                "error": (
                    "Araştırma önerileri oluşturulamadı. Lütfen tekrar deneyin."
                ),
                "details": safe_error_details(error),
            }
        ), 500
@app.route("/api/ai/suggested-questions", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_DOC_AI)
def ai_suggested_questions():
    """
    Generate suggested questions for the document whose text is sent
    in this request (document_text). No RAG index is needed: the
    generator works on the text directly, and without text no
    document is used.
    """
    try:
        data = request.get_json(silent=True) or {}

        document_text = _request_document_text(data)

        if not document_text:
            return jsonify(
                {
                    "error": "No document has been indexed yet."
                }
            ), 400

        llm_config = get_llm_config()
        model = llm_config.get("model")

        if not model:
            return jsonify(
                {
                    "error": "LLM model is not configured."
                }
            ), 500

        try:
            generator = DocumentQuestionGenerator(
                model=model,
            )

            questions = generator.generate(
                document_text=document_text,
            )

        except Exception as primary_error:
            error_message = str(primary_error)

            if (
                "MODEL_NOT_AVAILABLE" not in error_message
                and "model_not_available" not in error_message.lower()
            ):
                raise

            fallback_model = llm_config.get("fallback_model")

            if not fallback_model or fallback_model == model:
                raise

            print(
                f"[AI QUESTIONS] Primary model unavailable. "
                f"Trying fallback: {fallback_model}",
                flush=True,
            )

            fallback_generator = DocumentQuestionGenerator(
                model=fallback_model,
            )

            questions = fallback_generator.generate(
                document_text=document_text,
            )

        return jsonify(
            {
                "success": True,
                "questions": questions,
            }
        )

    except Exception as error:
        print(
            f"[AI QUESTIONS] "
            f"{safe_error_summary(error)}",
            flush=True,
        )

        return jsonify(
            {
                "error": "Hazır sorular oluşturulamadı. Lütfen tekrar deneyin.",
                "details": safe_error_details(error),
            }
        ), 500
    
@app.route("/api/ai/index-document", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_DOC_AI)
def ai_index_document():
    """
    Pre-warm the RAG cache for this document text. It does not select
    a "current document": later RAG requests must still send their own
    document_text and are answered from the index of that text only.

    Expected JSON:
        {
            "text": "..."
        }
    """
    try:
        data = request.get_json(silent=True) or {}
        text = _request_document_text(data, field="text")

        if not text:
            return jsonify(
                {
                    "error": "Document text is required."
                }
            ), 400

        if len(text) > RAG_MAX_DOCUMENT_CHARS:
            return jsonify(
                {
                    "error": RAG_DOCUMENT_TOO_LONG_ERROR,
                }
            ), 413

        try:
            retriever = _get_rag_retriever(text)
        except RagIndexBusyError:
            return _rag_busy_response()

        return jsonify(
            {
                "success": True,
                "chunk_count": len(retriever.vector_store.chunks),
            }
        )

    except Exception as error:
        print(
            f"[AI INDEX] {safe_error_summary(error)}",
            flush=True,
        )

        return jsonify(
            {
                "error": "Belge yapay zekâ araçları için hazırlanamadı.",
                "details": safe_error_details(error),
            }
        ), 500

@app.route("/api/ai/predictions", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_DOC_AI)
def ai_predictions():
    try:
        data = request.get_json(silent=True) or {}

        document_text = str(
            data.get("document_text", "")
        ).strip()

        if not document_text:
            return jsonify({
                "success": False,
                "error": "Document text is required.",
            }), 400

        llm_config = get_llm_config()
        model = llm_config.get("model")

        if not model:
            return jsonify({
                "success": False,
                "error": "LLM model is not configured.",
            }), 500

        generator = DocumentPredictionGenerator(
            model=model
        )

        result = generator.generate(
            document_text=document_text
        )

        return jsonify({
            "success": True,
            "analysis": result,
        })

    except Exception as error:
        print(
            "[AI PREDICTIONS]",
            safe_error_summary(error),
            flush=True,
        )

        return jsonify({
            "success": False,
            "error": "Tahminler oluşturulamadı. Lütfen tekrar deneyin.",
            "details": safe_error_details(error),
        }), 500

@app.route("/api/ai/five-w-one-h", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_DOC_AI)
def ai_five_w_one_h():
        try:
            data = request.get_json(silent=True) or {}

            document_text = str(
                data.get("document_text") or ""
            ).strip()

            if not document_text:
                return jsonify(
                    {
                        "success": False,
                        "error": "Document text is required.",
                    }
                ), 400

            llm_config = get_llm_config()
            model = llm_config.get("model")

            if not model:
                return jsonify(
                    {
                        "success": False,
                        "error": "LLM model is not configured.",
                    }
                ), 500

            analyzer = FiveWOneHAnalyzer(
                model=model,
            )

            analysis = analyzer.analyze(
                document_text=document_text,
            )

            return jsonify(
                {
                    "success": True,
                    "analysis": analysis,
                }
            )

        except Exception as error:
            print(
                f"[5N1K] {safe_error_summary(error)}",
                flush=True,
            )

            return jsonify(
                {
                    "success": False,
                    "error": "5N1K analizi yapılamadı. Lütfen tekrar deneyin.",
                    "details": safe_error_details(error),
                }
            ), 500
        
@app.route("/api/ai/ask", methods=["POST"])
@member_or_guest_required
@cost_limited(COST_DOC_AI)
def ai_ask_document():
    """
    Answer a question using only the document whose text is sent in
    this request.

    Expected JSON:
        {
            "question": "...",
            "document_text": "..."
        }
    """
    try:
        data = request.get_json(silent=True) or {}
        document_text = _request_document_text(data)

        if not document_text:
            return jsonify(
                {
                    "error": "document_text is required."
                }
            ), 400

        if len(document_text) > RAG_MAX_DOCUMENT_CHARS:
            return jsonify(
                {
                    "error": RAG_DOCUMENT_TOO_LONG_ERROR,
                }
            ), 413

        question = (data.get("question") or "").strip()

        if not question:
            return jsonify(
                {
                    "error": "Question is required."
                }
            ), 400

        model = get_llm_config().get("model")

        if not model:
            return jsonify(
                {
                    "error": "LLM model is not configured."
                }
            ), 500

        try:
            retriever = _get_rag_retriever(document_text)
        except RagIndexBusyError:
            return _rag_busy_response()
        document_qa = _new_document_qa(retriever, model)

        result = document_qa.answer(
            question=question,
            top_k=3,
        )

        return jsonify(
            {
                "success": True,
                "answer": result["answer"],
                "sources": result["sources"],
            }
        )

    except Exception as error:
        print(
            f"[AI ASK] {safe_error_summary(error)}",
            flush=True,
        )

        return jsonify(
            {
                "error": "Belgeyle ilgili soru yanıtlanamadı. Lütfen tekrar deneyin.",
                "details": safe_error_details(error),
            }
        ), 500
    
@app.route("/api/health", methods=["GET"])
def health():
    return jsonify(
        {
            "status": "ok"
        }
    )


@app.route("/api/dictionary/search", methods=["GET"])
@ip_limited("DICTIONARY_IP", "dictionary")
def search_dictionary():
    query = (request.args.get("q") or "").strip()
    try:
        limit = min(int(request.args.get("limit", 20)), 100)
    except (TypeError, ValueError):
        limit = 20

    if not query or len(query) < 2:
        return jsonify({"results": [], "total_matches": 0})

    query_lower = normalize_for_search(query)
    # Günümüz Türkçesiyle arama yapılıp Osmanlıcası bulunabilsin diye tanım
    # metninde de eşleşme aranıyor — ör. "gemi" yazınca "sefine" bulunabilsin.
    # Kelime sınırında arama yapılıyor (bare "in" gibi çok kısa/ortak parçalar
    # her tanımda rastgele eşleşip gürültü yaratmasın diye).
    def_query_re = re.compile(r'\b' + re.escape(query_lower) + r'\b') if len(query_lower) >= 3 else None

    exact, prefix, contains = [], [], []
    in_definition = []  # (eşleşmenin tanımdaki konumu, entry) — bkz. aşağıdaki sıralama notu
    for entry in DICTIONARY_ENTRIES:
        word_lower = normalize_for_search(entry["word"])
        if word_lower == query_lower:
            exact.append(entry)
        elif word_lower.startswith(query_lower):
            prefix.append(entry)
        elif query_lower in word_lower:
            contains.append(entry)
        elif def_query_re:
            m = def_query_re.search(normalize_for_search(entry["definition"]))
            if m:
                in_definition.append((m.start(), entry))

    prefix.sort(key=lambda e: turkish_lower(e["word"]))
    contains.sort(key=lambda e: turkish_lower(e["word"]))
    # Tanım-eşleşmelerini alfabetik değil, eşleşen kelimenin tanımda NE KADAR
    # ERKEN geçtiğine göre sırala: gerçek karşılık genelde POS etiketinden
    # sonra ilk kelime olarak gelir (örn. "sefine (a.i.) : gemi, vapur."),
    # oysa "gemi" kelimesi uzun bir açıklamanın ortasında da geçebilir
    # (örn. "gemi kılavuzu") — alfabetik sıralama gerçek karşılığı sona atardı.
    in_definition.sort(key=lambda t: (t[0], turkish_lower(t[1]["word"])))
    in_definition = [e for _, e in in_definition]

    word_hits = exact + prefix + contains
    ordered = word_hits + in_definition

    # DICTIONARY_ENTRIES'teki paylaşılan dict'leri değiştirmeden, sadece
    # döndürülecek sayfa için "matched_in" eklenmiş kopyalar üretiliyor.
    results = [
        {**e, "matched_in": "word" if i < len(word_hits) else "definition"}
        for i, e in enumerate(ordered[:limit])
    ]

    return jsonify({
        "results": results,
        "total_matches": len(ordered),
        "query": query,
    })


@app.route("/api/dictionary/letter", methods=["GET"])
@ip_limited("DICTIONARY_IP", "dictionary")
def browse_dictionary_by_letter():
    letter = (request.args.get("letter") or "").strip()
    if not letter:
        return jsonify({"results": [], "total": 0})
    letter_lower = normalize_for_search(letter)[:1]

    try:
        offset = max(int(request.args.get("offset", 0)), 0)
    except (TypeError, ValueError):
        offset = 0
    try:
        limit = min(max(int(request.args.get("limit", 40)), 1), 100)
    except (TypeError, ValueError):
        limit = 40

    # "â" ile başlayan kelimeler de "A" harfinin altında görünsün diye
    # şapka normalize edilerek filtreleniyor; sıralamada da önce bu
    # normalize edilmiş hâl, eşitlik durumunda da orijinal (şapkalı) yazım
    # kullanılıyor — böylece "a..." ve "â..." kelimeleri aynı listede
    # harf sırasına göre karışık ama tutarlı biçimde dizilir.
    matches = [e for e in DICTIONARY_ENTRIES if normalize_for_search(e["word"])[:1] == letter_lower]
    matches.sort(key=lambda e: (normalize_for_search(e["word"]), turkish_lower(e["word"])))

    return jsonify({
        "results": matches[offset:offset + limit],
        "total": len(matches),
        "offset": offset,
    })


@app.route("/api/dictionary/random", methods=["GET"])
@ip_limited("DICTIONARY_IP", "dictionary")
def random_dictionary_entry():
    if not DICTIONARY_ENTRIES:
        return jsonify({"error": "Sözlük verisi yüklenemedi."}), 503

    count_param = request.args.get("count")
    if count_param is None:
        # count verilmezse eski davranış: tek bir giriş, düz obje olarak
        # (geriye dönük uyumluluk — navbar aramasındaki "rastgele kelime"
        # düğmesi bunu bekliyor).
        return jsonify(random.choice(DICTIONARY_ENTRIES))

    try:
        count = min(max(int(count_param), 1), 50)
    except (TypeError, ValueError):
        count = 24
    return jsonify({"results": random.sample(DICTIONARY_ENTRIES, min(count, len(DICTIONARY_ENTRIES)))})


@app.route("/api/contact", methods=["POST"])
@ip_limited("CONTACT_IP", "contact")
def submit_contact_message():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip()
    message = (data.get("message") or "").strip()

    if not name or not email or not message:
        return jsonify({"error": "Ad, e-posta ve mesaj alanları zorunludur."}), 400

    contact_message = ContactMessage(name=name, email=email, message=message)
    db.session.add(contact_message)
    db.session.commit()

    return jsonify({"success": True}), 201


@app.route("/api/auth/register", methods=["POST"])
@ip_limited("REGISTER_IP", "register")
def register():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    full_name = (data.get("full_name") or "").strip()

    if not email or not password:
        return jsonify({"error": "E-posta ve şifre zorunludur."}), 400

    if len(password) < 6:
        return jsonify({"error": "Şifre en az 6 karakter olmalıdır."}), 400

    if User.query.filter_by(email=email).first():
        return jsonify({"error": "Bu e-posta ile zaten bir hesap var."}), 409

    password_hash = bcrypt.generate_password_hash(password).decode("utf-8")
    new_user = User(email=email, password_hash=password_hash, full_name=full_name or None)

    db.session.add(new_user)
    db.session.commit()

    return jsonify({"message": "Kayıt başarılı.", "user_id": new_user.id}), 201
@app.route("/api/auth/login", methods=["POST"])
@ip_limited("LOGIN_IP", "login")
# Failed attempts per (account, IP): tight, but an attacker elsewhere
# cannot lock the user out. Skipped while the IP is unverified, because
# then every caller would share one IP key.
@limiter.shared_limit(
    lambda: limit_value("LOGIN_FAILED_ACCOUNT_IP"),
    scope="login:account-ip",
    key_func=_login_account_ip_key,
    exempt_when=lambda: not PROXY_IP_VERIFIED or not _login_account(),
    deduct_when=_login_failed,
    error_message="login|user",
)
# Failed attempts per account from anywhere: loose, stops distributed
# guessing without making a lock-out cheap.
@limiter.shared_limit(
    lambda: limit_value("LOGIN_FAILED_ACCOUNT"),
    scope="login:account",
    key_func=_login_account_key,
    exempt_when=lambda: not _login_account(),
    deduct_when=_login_failed,
    error_message="login|user",
)
def login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not email or not password:
        return jsonify({"error": "E-posta ve şifre zorunludur."}), 400

    member_secret = os.getenv("JWT_SECRET_KEY")
    if not secret_usable(member_secret):
        return _auth_unavailable()

    user = User.query.filter_by(email=email).first()

    if not user or not bcrypt.check_password_hash(user.password_hash, password):
        return jsonify({"error": "E-posta veya şifre hatalı."}), 401

    token_id = str(uuid.uuid4())

    token = jwt.encode(
        {
            "user_id": user.id,
            "jti": token_id,
            "exp": datetime.utcnow() + timedelta(days=7),
        },
        member_secret,
        algorithm="HS256",
    )

    return jsonify({"token": token, "user_id": user.id, "email": user.email})
def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token, present = _request_bearer_token()

        if not present:
            return _auth_error("Giriş yapmanız gerekiyor.", "member_token_required")

        if token is None:
            return _auth_failure_response("Giriş yapmanız gerekiyor.", "member_token_required")

        try:
            current_user, _ = _verify_member_token(token)
        except AccessTokenError as error:
            if error.code == "auth_unavailable":
                return _auth_unavailable()
            if error.code == "member_token_expired":
                return _auth_failure_response("Oturumunuzun süresi dolmuş, tekrar giriş yapın.", error.code)
            if error.code == "member_token_revoked":
                return _auth_failure_response("Bu oturum sonlandırılmış, tekrar giriş yapın.", error.code)
            if error.code == "member_user_not_found":
                return _auth_failure_response("Kullanıcı bulunamadı.", error.code)
            # Guest tokens, unknown kid, other algorithms, missing claims.
            return _auth_failure_response("Geçersiz oturum.", "member_token_invalid")

        g.principal = {"kind": "member", "id": current_user.id}
        g.rate_limit_key = f"user:{current_user.id}"
        g.client_ip = _client_ip()

        return f(current_user, *args, **kwargs)

    return decorated


@app.route("/api/auth/logout", methods=["POST"])
@token_required
@member_limited()
def logout(current_user):
    auth_header = request.headers.get("Authorization", "")
    token = auth_header.split(" ", 1)[1]
    payload = jwt.decode(token, os.getenv("JWT_SECRET_KEY"), algorithms=["HS256"])

    db.session.add(TokenBlocklist(jti=payload["jti"]))
    db.session.commit()

    return jsonify({"message": "Çıkış yapıldı."})
@app.route("/api/auth/me", methods=["GET"])
@token_required
@member_limited()
def get_current_user(current_user):
    avatar_url = None
    if current_user.avatar_storage_path and supabase_client is not None:
        try:
            signed_results = supabase_client.storage.from_(AVATARS_BUCKET).create_signed_urls(
                [current_user.avatar_storage_path], 300
            )
            if signed_results:
                avatar_url = signed_results[0].get("signedURL") or signed_results[0].get("signedUrl")
        except Exception:
            pass

    return jsonify({
        "user_id": current_user.id,
        "email": current_user.email,
        "created_at": current_user.created_at.isoformat() + "Z",
        "full_name": current_user.full_name,
        "title": current_user.title,
        "specialty": current_user.specialty,
        "phone": current_user.phone,
        "bio": current_user.bio,
        "institution": current_user.institution,
        "avatar_url": avatar_url,
    })


@app.route("/api/profile", methods=["PUT"])
@token_required
@member_limited()
def update_profile(current_user):
    data = request.get_json(silent=True) or {}

    # Hepsi opsiyonel — sadece gönderilen alanlar güncellenir (kısmi
    # güncelleme). Boş string None'a çevrilmiyor; kullanıcı bir alanı
    # bilerek boşaltmak isteyebilir (örn. unvanını silmek).
    for field in ("full_name", "title", "specialty", "phone", "bio", "institution"):
        if field in data:
            setattr(current_user, field, (data.get(field) or "").strip() or None)

    db.session.commit()

    return jsonify({
        "message": "Profil güncellendi.",
        "full_name": current_user.full_name,
        "title": current_user.title,
        "specialty": current_user.specialty,
        "phone": current_user.phone,
        "bio": current_user.bio,
        "institution": current_user.institution,
    })


ALLOWED_AVATAR_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}


@app.route("/api/profile/avatar", methods=["POST"])
@token_required
@member_limited("MEMBER_AVATAR")
def upload_avatar(current_user):
    if supabase_client is None:
        return jsonify({"error": "Dosya depolama servisi şu anda yapılandırılmamış."}), 503
    if "file" not in request.files:
        return jsonify({"error": "Dosya bulunamadı."}), 400

    uploaded_file = request.files["file"]

    if uploaded_file.filename == "":
        return jsonify({"error": "Dosya seçilmedi."}), 400

    original_filename = secure_filename(uploaded_file.filename)
    extension = original_filename.rsplit(".", 1)[-1].lower() if "." in original_filename else ""

    if extension not in ALLOWED_AVATAR_EXTENSIONS:
        return jsonify({"error": "Sadece JPG, PNG ve WEBP görselleri yüklenebilir."}), 400

    file_bytes = uploaded_file.read()
    old_storage_path = current_user.avatar_storage_path
    storage_path = f"{current_user.id}/{uuid.uuid4()}.{extension}"

    try:
        supabase_client.storage.from_(AVATARS_BUCKET).upload(
            storage_path,
            file_bytes,
            {"content-type": uploaded_file.mimetype},
        )
    except Exception as error:
        return jsonify({"error": "Görsel depolamaya yüklenemedi.", "error_id": log_error("storage:avatar-upload", error)}), 502

    current_user.avatar_storage_path = storage_path
    db.session.commit()

    if old_storage_path:
        try:
            supabase_client.storage.from_(AVATARS_BUCKET).remove([old_storage_path])
        except Exception:
            pass

    avatar_url = None
    try:
        signed_results = supabase_client.storage.from_(AVATARS_BUCKET).create_signed_urls(
            [storage_path], 300
        )
        if signed_results:
            avatar_url = signed_results[0].get("signedURL") or signed_results[0].get("signedUrl")
    except Exception:
        pass

    return jsonify({"message": "Profil fotoğrafı güncellendi.", "avatar_url": avatar_url})


@app.route("/api/auth/password", methods=["PUT"])
@token_required
@member_limited("MEMBER_PASSWORD")
def change_password(current_user):
    data = request.get_json(silent=True) or {}
    current_password = data.get("current_password") or ""
    new_password = data.get("new_password") or ""

    if not current_password or not new_password:
        return jsonify({"error": "Mevcut ve yeni şifre zorunludur."}), 400

    if not bcrypt.check_password_hash(current_user.password_hash, current_password):
        return jsonify({"error": "Mevcut şifre hatalı."}), 401

    if len(new_password) < 6:
        return jsonify({"error": "Yeni şifre en az 6 karakter olmalıdır."}), 400

    current_user.password_hash = bcrypt.generate_password_hash(new_password).decode("utf-8")
    db.session.commit()

    return jsonify({"message": "Şifreniz güncellendi."})
@app.route("/api/documents/upload", methods=["POST"])
@token_required
@member_limited("MEMBER_UPLOAD")
def upload_document(current_user):
    if supabase_client is None:
        return jsonify({"error": "Dosya depolama servisi şu anda yapılandırılmamış."}), 503
    if "file" not in request.files:
        return jsonify({"error": "Dosya bulunamadı."}), 400

    uploaded_file = request.files["file"]

    if uploaded_file.filename == "":
        return jsonify({"error": "Dosya seçilmedi."}), 400

    original_filename = secure_filename(uploaded_file.filename)
    extension = original_filename.rsplit(".", 1)[-1].lower() if "." in original_filename else ""

    if extension not in ALLOWED_DOCUMENT_EXTENSIONS:
        return jsonify({"error": "Sadece PDF, DOC, DOCX ve TXT dosyaları yüklenebilir."}), 400

    file_bytes = uploaded_file.read()
    storage_path = f"{current_user.id}/{uuid.uuid4()}_{original_filename}"

    try:
        supabase_client.storage.from_(DOCUMENTS_BUCKET).upload(
            storage_path,
            file_bytes,
            {"content-type": uploaded_file.mimetype},
        )
    except Exception as error:
        return jsonify({"error": "Dosya depolamaya yüklenemedi.", "error_id": log_error("storage:document-upload", error)}), 502

    new_document = Document(
        user_id=current_user.id,
        filename=original_filename,
        storage_path=storage_path,
        file_type=extension,
        file_size=len(file_bytes),
    )

    db.session.add(new_document)
    db.session.commit()

    return jsonify({
        "message": "Dosya yüklendi.",
        "document_id": new_document.id,
        "filename": new_document.filename,
        "file_type": new_document.file_type,
        "file_size": new_document.file_size,
    }), 201


@app.route("/api/documents", methods=["GET"])
@token_required
@member_limited()
def list_documents(current_user):
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 20, type=int)
    per_page = min(per_page, 100)
    search_query = (request.args.get("q") or "").strip()

    documents_query = Document.query.filter_by(user_id=current_user.id)

    if search_query:
        # Sadece başlık/dosya adına değil, belgenin gerçek içeriğine
        # (Osmanlıca metin, harf çevirisi, Türkçe/İngilizce çeviri, özet)
        # göre de arama yapılabilsin diye DocumentText/DocumentAnalysis'e
        # LEFT JOIN atıp hepsinde ILIKE ile arıyoruz. 1:1 ilişki olduğu
        # için (her belgenin en fazla bir metin/analiz satırı) join'in
        # tekrar eden Document satırı üretme riski yok.
        pattern = f"%{search_query}%"
        documents_query = (
            documents_query
            .outerjoin(DocumentText, DocumentText.document_id == Document.id)
            .outerjoin(DocumentAnalysis, DocumentAnalysis.document_id == Document.id)
            .filter(
                db.or_(
                    Document.filename.ilike(pattern),
                    DocumentAnalysis.title.ilike(pattern),
                    DocumentAnalysis.summary.ilike(pattern),
                    DocumentText.ocr_text.ilike(pattern),
                    DocumentText.translit_text.ilike(pattern),
                    DocumentText.trans_text.ilike(pattern),
                    DocumentText.trans_modern_text.ilike(pattern),
                    DocumentText.trans_text_en.ilike(pattern),
                )
            )
        )

    pagination = (
        documents_query
        .order_by(Document.uploaded_at.desc())
        .paginate(page=page, per_page=per_page, error_out=False)
    )
    doc_ids = [doc.id for doc in pagination.items]

    # Sayfadaki belgelerin analizini belge başına ayrı sorgu yerine tek
    # sorguda çekip id'ye göre eşliyoruz (N+1 sorgu sorununu önler).
    analyses_by_doc_id = {
        analysis.document_id: analysis
        for analysis in DocumentAnalysis.query.filter(DocumentAnalysis.document_id.in_(doc_ids)).all()
    } if doc_ids else {}

    def _display_title(doc):
        analysis = analyses_by_doc_id.get(doc.id)
        return (analysis.title if analysis else None) or doc.filename

    def _short_summary(doc):
        # "Belgelerim" listesinde küçük bir önizleme olarak gösterilir —
        # tam özet ancak /analyze çağrısında (kayıtlıysa önbellekten) gelir.
        analysis = analyses_by_doc_id.get(doc.id)
        summary = (analysis.summary if analysis else "") or ""
        summary = summary.strip()
        if len(summary) > 140:
            summary = summary[:140].rstrip() + "…"
        return summary

    def _document_type(doc):
        analysis = analyses_by_doc_id.get(doc.id)
        return analysis.document_type if analysis else None

    def _script_type(doc):
        analysis = analyses_by_doc_id.get(doc.id)
        return analysis.script_type if analysis else None

    # search.html'deki arama sonuçlarında ikincil satır (yer + yazı türü)
    # için — belge başına ayrı sorgu yerine tek sorguda ilk "place"
    # entity'sini çekip eşliyoruz (N+1 sorgu sorununu önler).
    first_place_by_doc_id = {}
    if doc_ids:
        place_entities = (
            DocumentEntity.query
            .filter(DocumentEntity.document_id.in_(doc_ids), DocumentEntity.category == "place")
            .order_by(DocumentEntity.id.asc())
            .all()
        )
        for entity in place_entities:
            first_place_by_doc_id.setdefault(entity.document_id, entity.text)

    def _place(doc):
        return first_place_by_doc_id.get(doc.id)

    # Bucket private olduğu için doğrudan public URL çalışmıyor — kısa
    # ömürlü (5 dk) imzalı indirme linkleri üretiyoruz. Sayfadaki TÜM
    # belgeleri (görsel olsun olmasın, indirme butonu için) tek istekte
    # imzalıyoruz; belge başına ayrı bir Supabase isteği atmak listede
    # gözle görülür bir yavaşlığa yol açıyordu.
    signed_urls_by_path = {}
    all_paths = [doc.storage_path for doc in pagination.items]

    if all_paths and supabase_client is not None:
        try:
            signed_results = supabase_client.storage.from_(DOCUMENTS_BUCKET).create_signed_urls(all_paths, 300)
            for result in signed_results:
                url = result.get("signedURL") or result.get("signedUrl")
                if result.get("path") and url:
                    signed_urls_by_path[result["path"]] = url
        except Exception:
            pass

    def _thumbnail_url(doc):
        if doc.file_type not in {"png", "jpg", "jpeg", "webp"}:
            return None
        return signed_urls_by_path.get(doc.storage_path)

    def _download_url(doc):
        return signed_urls_by_path.get(doc.storage_path)

    return jsonify({
        "documents": [
            {
                "id": doc.id,
                "filename": doc.filename,
                "title": _display_title(doc),
                "document_type": _document_type(doc),
                "script_type": _script_type(doc),
                "place": _place(doc),
                "file_type": doc.file_type,
                "file_size": doc.file_size,
                "summary": _short_summary(doc),
                "thumbnail_url": _thumbnail_url(doc),
                "download_url": _download_url(doc),
                "uploaded_at": doc.uploaded_at.isoformat() + "Z",
                "updated_at": doc.updated_at.isoformat() + "Z",
            }
            for doc in pagination.items
        ],
        "page": pagination.page,
        "per_page": per_page,
        "total_documents": pagination.total,
        "total_pages": pagination.pages,
    })
@app.route("/api/documents/<int:document_id>", methods=["DELETE"])
@token_required
@member_limited()
def delete_document(current_user, document_id):
    document = Document.query.filter_by(id=document_id, user_id=current_user.id).first()
    if supabase_client is None:
        return jsonify({"error": "Dosya depolama servisi şu anda yapılandırılmamış."}), 503
    if not document:
        return jsonify({"error": "Belge bulunamadı."}), 404

    try:
        supabase_client.storage.from_(DOCUMENTS_BUCKET).remove([document.storage_path])
    except Exception as error:
        return jsonify({"error": "Dosya depolamadan silinemedi.", "error_id": log_error("storage:document-delete", error)}), 502

    db.session.delete(document)
    db.session.commit()

    return jsonify({"message": "Belge silindi."})
@app.route("/api/documents/<int:document_id>", methods=["PUT"])
@token_required
@member_limited()
def update_document(current_user, document_id):
    document = Document.query.filter_by(id=document_id, user_id=current_user.id).first()

    if not document:
        return jsonify({"error": "Belge bulunamadı."}), 404

    uploaded_file = request.files.get("file")
    new_display_name = (request.form.get("filename") or "").strip()

    if not uploaded_file and not new_display_name:
        return jsonify({
            "error": "Değiştirmek için bir dosya veya yeni bir belge adı göndermelisiniz."
        }), 400

    # Sadece isim değişikliği — dosyaya/depolamaya hiç dokunulmaz. Belge
    # kaydı yeni bir görsel/dosya ile değil, sadece görünen adıyla
    # güncellenir (bkz. "Belgelerim" içindeki yeniden adlandırma).
    if new_display_name:
        document.filename = secure_filename(new_display_name) or new_display_name

    if uploaded_file:
        if supabase_client is None:
            return jsonify({"error": "Dosya depolama servisi şu anda yapılandırılmamış."}), 503

        if uploaded_file.filename == "":
            return jsonify({"error": "Dosya seçilmedi."}), 400

        uploaded_name = secure_filename(uploaded_file.filename)
        extension = uploaded_name.rsplit(".", 1)[-1].lower() if "." in uploaded_name else ""

        # Genel belge yükleme (PDF/DOC/DOCX/TXT) ile çeviri geçmişindeki
        # görsellerin (PNG/JPG/vb.) her ikisi de bu uçtan geçebilsin diye iki
        # izin listesi birleştiriliyor — orijinal genel-belge davranışı
        # değişmiyor, sadece görsel uzantılarına da izin ekleniyor.
        allowed_extensions = ALLOWED_DOCUMENT_EXTENSIONS | {"png", "jpg", "jpeg", "webp"}

        if extension not in allowed_extensions:
            return jsonify({
                "error": "Sadece PDF, DOC, DOCX, TXT, PNG, JPG veya WEBP dosyaları yüklenebilir."
            }), 400

        file_bytes = uploaded_file.read()
        new_storage_path = f"{current_user.id}/{uuid.uuid4()}_{uploaded_name}"

        try:
            supabase_client.storage.from_(DOCUMENTS_BUCKET).upload(
                new_storage_path,
                file_bytes,
                {"content-type": uploaded_file.mimetype},
            )
        except Exception as error:
            return jsonify({"error": "Dosya depolamaya yüklenemedi.", "error_id": log_error("storage:document-upload", error)}), 502

        old_storage_path = document.storage_path

        # Yalnızca dosya değiştirildiğinde ve kullanıcı ayrıca yeni bir isim
        # GÖNDERMEDİYSE, görünen adı yeni dosyanın adına güncelle — isim de
        # ayrıca gönderilmişse (ikisi aynı anda değiştirilmişse) yukarıda
        # zaten ayarlanmış olan isim korunur.
        if not new_display_name:
            document.filename = uploaded_name

        document.storage_path = new_storage_path
        document.file_type = extension
        document.file_size = len(file_bytes)

        db.session.commit()

        try:
            supabase_client.storage.from_(DOCUMENTS_BUCKET).remove([old_storage_path])
        except Exception:
            pass
    else:
        db.session.commit()

    return jsonify({
        "message": "Belge güncellendi.",
        "document_id": document.id,
        "filename": document.filename,
        "file_type": document.file_type,
        "file_size": document.file_size,
        "updated_at": document.updated_at.isoformat() + "Z",
    })

@app.route("/api/documents/<int:document_id>/analyze", methods=["POST"])
@token_required
@cost_limited(COST_TRANSLATE)
@member_limited()
def analyze_document(current_user, document_id):
    document = Document.query.filter_by(id=document_id, user_id=current_user.id).first()

    if not document:
        return jsonify({"error": "Belge bulunamadı."}), 404

    force_refresh = request.args.get("force") == "true"

    existing_text = DocumentText.query.filter_by(document_id=document.id).first()
    existing_analysis = DocumentAnalysis.query.filter_by(document_id=document.id).first()

    if existing_text and existing_analysis and not force_refresh:
        entities = _document_entities_by_category(document.id)
        return jsonify({
            "cached": True,
            "ocr": existing_text.ocr_text,
            "translit": existing_text.translit_text,
            "trans": existing_text.trans_text,
            "trans_modern": existing_text.trans_modern_text,
            "trans_en": existing_text.trans_text_en,
            "title": existing_analysis.title,
            "document_type": existing_analysis.document_type,
            "style": existing_analysis.style,
            "summary": existing_analysis.summary,
            "script_type": existing_analysis.script_type,
            "script_purpose": existing_analysis.script_purpose,
            "period_estimate": existing_analysis.period_estimate,
            "date_hijri": existing_analysis.date_hijri,
            "date_gregorian": existing_analysis.date_gregorian,
            "notes": existing_analysis.notes,
            "confidence": existing_analysis.confidence,
            "people": entities["people"],
            "places": entities["places"],
            "concepts": entities["concepts"],
            "key_points": entities["key_points"],
        })

    if supabase_client is None:
        return jsonify({"error": "Dosya depolama servisi şu anda yapılandırılmamış."}), 503

    try:
        llm_config = get_llm_config()
        model = llm_config.get("model")
        generation = llm_config.get("generation") or {}
        temperature = generation.get("temperature", 0.2)
        max_tokens = generation.get("max_tokens", 4096)
    except (FileNotFoundError, ValueError) as error:
        return jsonify({
            "error": "Model yapılandırması (configs/llm.yaml) okunamadı.",
            "error_id": log_error("document-analyze:config", error),
        }), 500

    api_key = (os.getenv("RELAY_API_KEY") or "").strip()
    base_url = (os.getenv("RELAY_BASE_URL") or "").strip()

    if not api_key or not base_url:
        return jsonify({"error": "RELAY_API_KEY/RELAY_BASE_URL yapılandırılmamış."}), 500

    try:
        image_bytes = supabase_client.storage.from_(DOCUMENTS_BUCKET).download(document.storage_path)
    except Exception as error:
        return jsonify({"error": "Dosya depolamadan indirilemedi.", "error_id": log_error("storage:document-download", error)}), 502

    client = OpenAI(api_key=api_key, base_url=base_url)
    messages = _build_messages(ANALYSIS_PROMPT, image_bytes)

    result = _get_relay_result(client, model, messages, temperature, max_tokens, label="document-analyze")

    if not result["ok"]:
        if result["reason"] == "network":
            return jsonify(result["message"]), result["status_code"]
        return jsonify({"error": "Belge analiz edilemedi, model kullanılabilir bir sonuç üretemedi."}), 502

    parsed = result["parsed"]

    if not existing_text:
        existing_text = DocumentText(document_id=document.id)
        db.session.add(existing_text)

    existing_text.ocr_text = parsed.get("ocr", "")
    existing_text.translit_text = parsed.get("translit", "")
    existing_text.trans_text = parsed.get("trans", "")
    existing_text.trans_modern_text = parsed.get("trans_modern", "")
    existing_text.trans_text_en = parsed.get("trans_en", "")

    if not existing_analysis:
        existing_analysis = DocumentAnalysis(document_id=document.id)
        db.session.add(existing_analysis)
    existing_analysis.title = parsed.get("title")
    existing_analysis.document_type = parsed.get("document_type")
    existing_analysis.style = parsed.get("style")
    existing_analysis.summary = parsed.get("summary")
    existing_analysis.script_type = parsed.get("script_type")
    existing_analysis.script_purpose = parsed.get("script_purpose")
    existing_analysis.period_estimate = parsed.get("period_estimate")
    existing_analysis.date_hijri = parsed.get("date_hijri")
    existing_analysis.date_gregorian = parsed.get("date_gregorian")
    existing_analysis.notes = parsed.get("notes")
    existing_analysis.confidence = parsed.get("confidence")

    _replace_document_entities(document.id, parsed)

    db.session.commit()

    entities = _document_entities_by_category(document.id)

    return jsonify({
        "cached": False,
        "ocr": existing_text.ocr_text,
        "translit": existing_text.translit_text,
        "trans": existing_text.trans_text,
        "trans_modern": existing_text.trans_modern_text,
        "trans_en": existing_text.trans_text_en,
        "title": existing_analysis.title,
        "document_type": existing_analysis.document_type,
        "style": existing_analysis.style,
        "summary": existing_analysis.summary,
        "script_type": existing_analysis.script_type,
        "script_purpose": existing_analysis.script_purpose,
        "period_estimate": existing_analysis.period_estimate,
        "date_hijri": existing_analysis.date_hijri,
        "date_gregorian": existing_analysis.date_gregorian,
        "notes": existing_analysis.notes,
        "confidence": existing_analysis.confidence,
        "people": entities["people"],
        "places": entities["places"],
        "concepts": entities["concepts"],
        "key_points": entities["key_points"],
    }), 201

@app.route("/api/documents/<int:document_id>/notes", methods=["POST"])
@token_required
@member_limited()
def create_note(current_user, document_id):
    document = Document.query.filter_by(
        id=document_id,
        user_id=current_user.id,
    ).first()

    if not document:
        return jsonify({"error": "Belge bulunamadı."}), 404

    data = request.get_json(silent=True) or {}

    content = str(data.get("content", "")).strip()
    source_type = str(data.get("source_type", "manual")).strip() or "manual"

    if not content:
        return jsonify({"error": "Not içeriği boş olamaz."}), 400

    note = Note(
        document_id=document.id,
        content=content,
        source_type=source_type,
    )

    db.session.add(note)
    db.session.commit()

    return jsonify({
        "message": "Not eklendi.",
        "note": {
            "id": note.id,
            "document_id": note.document_id,
            "content": note.content,
            "source_type": note.source_type,
            "is_completed": note.is_completed,
            "created_at": note.created_at.isoformat(),
            "updated_at": note.updated_at.isoformat(),
        },
    }), 201


@app.route("/api/documents/<int:document_id>/notes", methods=["GET"])
@token_required
@member_limited()
def get_notes(current_user, document_id):
    document = Document.query.filter_by(
        id=document_id,
        user_id=current_user.id,
    ).first()

    if not document:
        return jsonify({"error": "Belge bulunamadı."}), 404

    notes = (
        Note.query
        .filter_by(document_id=document.id)
        .order_by(Note.created_at.desc())
        .all()
    )

    return jsonify([
        {
            "id": note.id,
            "document_id": note.document_id,
            "content": note.content,
            "source_type": note.source_type,
            "is_completed": note.is_completed,
            "created_at": note.created_at.isoformat(),
            "updated_at": note.updated_at.isoformat(),
        }
        for note in notes
    ])

@app.route("/api/notes", methods=["GET"])
@token_required
@member_limited()
def get_all_notes(current_user):
    notes = (
        Note.query
        .join(Document, Note.document_id == Document.id)
        .filter(Document.user_id == current_user.id)
        .order_by(
            Document.id.desc(),
            Note.created_at.desc(),
        )
        .all()
    )

    return jsonify([
        {
            "id": note.id,
            "document_id": note.document_id,
            "document_name": (
                    note.document.analysis.title
                    if (
                        note.document.analysis
                        and note.document.analysis.title
                    )
                    else note.document.filename
                ),
            "content": note.content,
            "source_type": note.source_type,
            "is_completed": note.is_completed,
            "created_at": note.created_at.isoformat(),
            "updated_at": note.updated_at.isoformat(),
        }
        for note in notes
    ])

@app.route("/api/notes/<int:note_id>", methods=["PATCH"])
@token_required
@member_limited()
def update_note(current_user, note_id):
    note = (
        Note.query
        .join(Document, Note.document_id == Document.id)
        .filter(
            Note.id == note_id,
            Document.user_id == current_user.id,
        )
        .first()
    )

    if not note:
        return jsonify({"error": "Not bulunamadı."}), 404

    data = request.get_json(silent=True) or {}

    if "content" in data:
        content = str(data["content"]).strip()

        if not content:
            return jsonify({"error": "Not içeriği boş olamaz."}), 400

        note.content = content

    if "is_completed" in data:
        note.is_completed = bool(data["is_completed"])

    note.updated_at = datetime.utcnow()

    db.session.commit()

    return jsonify({
        "message": "Not güncellendi.",
        "note": {
            "id": note.id,
            "document_id": note.document_id,
            "content": note.content,
            "source_type": note.source_type,
            "is_completed": note.is_completed,
            "created_at": note.created_at.isoformat(),
            "updated_at": note.updated_at.isoformat(),
        },
    })

@app.route("/api/notes/<int:note_id>", methods=["DELETE"])
@token_required
@member_limited()
def delete_note(current_user, note_id):
    note = (
        Note.query
        .join(Document, Note.document_id == Document.id)
        .filter(
            Note.id == note_id,
            Document.user_id == current_user.id,
        )
        .first()
    )

    if not note:
        return jsonify({"error": "Not bulunamadı."}), 404

    db.session.delete(note)
    db.session.commit()

    return jsonify({
        "message": "Not silindi."
    })

@app.route("/api/documents/check-duplicate", methods=["POST"])
@token_required
@member_limited()
def check_duplicate_document(current_user):
    # Kullanıcı bir dosya seçtiğinde (çeviri/iyileştirme başlamadan önce)
    # ön yüzden çağrılır — orijinal dosyanın istemci tarafında hesaplanan
    # SHA-256 hash'ine bakıp bu kullanıcı için daha önce kaydedilmiş aynı
    # belge var mı diye bakar. Böylece gereksiz bir AI çağrısı yapılmadan
    # önce kullanıcı uyarılabilir.
    data = request.get_json(silent=True) or {}
    file_hash = (data.get("file_hash") or "").strip()

    if not file_hash:
        return jsonify({"duplicate": False})

    duplicate = Document.query.filter_by(user_id=current_user.id, file_hash=file_hash).first()

    if not duplicate:
        return jsonify({"duplicate": False})

    duplicate_analysis = DocumentAnalysis.query.filter_by(document_id=duplicate.id).first()
    existing_title = (duplicate_analysis.title if duplicate_analysis else None) or duplicate.filename

    return jsonify({
        "duplicate": True,
        "existing_document_id": duplicate.id,
        "existing_title": existing_title,
        "existing_uploaded_at": duplicate.uploaded_at.isoformat() + "Z" if duplicate.uploaded_at else None,
    })


@app.route("/api/translations/save", methods=["POST"])
def save_translation():
    auth_header = request.headers.get("Authorization", "")
    login_required_message = {"error": "Çeviri geçmişinizi kaydetmek için giriş yapmalısınız."}

    if not auth_header.startswith("Bearer "):
        return jsonify(login_required_message), 401

    token = auth_header.split(" ", 1)[1]

    try:
        current_user, _ = _verify_member_token(token)
    except AccessTokenError as error:
        if error.code == "auth_unavailable":
            return _auth_unavailable()
        return jsonify(login_required_message), 401

    # Same per-user buckets as @member_limited("MEMBER_UPLOAD"), counted
    # only after authentication succeeded.
    member_key = f"user:{current_user.id}"
    g.principal = {"kind": "member", "id": current_user.id}
    g.rate_limit_key = member_key
    outcome = _reserve_quotas(
        [
            ("MEMBER_GENERAL", member_key, "member:general", "user"),
            ("MEMBER_UPLOAD", member_key, "member:member_upload", "user"),
        ]
    )
    if outcome is _QUOTA_UNAVAILABLE:
        return _quota_unavailable_response()
    if outcome is not None:
        return _rate_limited_response("member", "user", outcome[1])

    if "image" not in request.files:
        return jsonify({"error": "image alanı zorunludur."}), 400

    uploaded_file = request.files["image"]

    if uploaded_file.filename == "":
        return jsonify({"error": "Görsel seçilmedi."}), 400

    result_json = request.form.get("result")

    if not result_json:
        return jsonify({"error": "Kaydedilecek çeviri sonucu (result) zorunludur."}), 400

    try:
        parsed = json.loads(result_json)
    except json.JSONDecodeError:
        return jsonify({"error": "result geçerli bir JSON değil."}), 400

    if supabase_client is None:
        return jsonify({"error": "Dosya depolama servisi şu anda yapılandırılmamış."}), 503

    original_filename = secure_filename(uploaded_file.filename) or "translation.png"
    extension = original_filename.rsplit(".", 1)[-1].lower() if "." in original_filename else "png"
    file_bytes = uploaded_file.read()
    # İyileştirilmiş (enhanced) görüntünün üretimi tam olarak bit-birebir
    # deterministik olmayabilir (aynı orijinal dosya iki kez yüklenip
    # iyileştirildiğinde farklı bir çıktı üretebilir), bu da bu hash'i tekrar
    # yükleme tespiti için güvenilmez kılardı. İstemci, orijinal dosyayı
    # (iyileştirmeden önce) kendisi hash'leyip gönderiyorsa onu esas alıyoruz;
    # göndermezse eskisi gibi bu isteğin (enhanced) baytlarına düşüyoruz.
    client_file_hash = (request.form.get("file_hash") or "").strip()
    file_hash = client_file_hash or hashlib.sha256(file_bytes).hexdigest()

    # "Üzerine yaz" onayı: istemci daha önce 409 aldığı için hangi belgenin
    # üzerine yazılacağını zaten biliyor — burada TEKRAR hash eşleşmesi
    # aramıyoruz, doğrudan o belgenin (sadece current_user'a aitse)
    # DocumentText/DocumentAnalysis/DocumentEntity satırlarını güncelliyoruz.
    # Görsel byte-birebir aynı olduğu için depoya yeniden yüklemiyoruz,
    # mevcut storage_path/dosya aynen kalıyor.
    overwrite_document_id = request.form.get("overwrite_document_id", type=int)
    if overwrite_document_id:
        target_document = Document.query.filter_by(
            id=overwrite_document_id, user_id=current_user.id
        ).first()
        if not target_document:
            return jsonify({"error": "Üzerine yazılacak belge bulunamadı."}), 404

        target_document.file_hash = file_hash

        existing_text = DocumentText.query.filter_by(document_id=target_document.id).first()
        if not existing_text:
            existing_text = DocumentText(document_id=target_document.id)
            db.session.add(existing_text)
        existing_text.ocr_text = parsed.get("ocr", "")
        existing_text.translit_text = parsed.get("translit", "")
        existing_text.trans_text = parsed.get("trans", "")
        existing_text.trans_modern_text = parsed.get("trans_modern", "")
        existing_text.trans_text_en = parsed.get("trans_en", "")

        existing_analysis = DocumentAnalysis.query.filter_by(document_id=target_document.id).first()
        if not existing_analysis:
            existing_analysis = DocumentAnalysis(document_id=target_document.id)
            db.session.add(existing_analysis)
        existing_analysis.title = parsed.get("title")
        existing_analysis.document_type = parsed.get("document_type")
        existing_analysis.style = parsed.get("style")
        existing_analysis.summary = parsed.get("summary")
        existing_analysis.script_type = parsed.get("script_type")
        existing_analysis.script_purpose = parsed.get("script_purpose")
        existing_analysis.period_estimate = parsed.get("period_estimate")
        existing_analysis.date_hijri = parsed.get("date_hijri")
        existing_analysis.date_gregorian = parsed.get("date_gregorian")
        existing_analysis.notes = parsed.get("notes")
        existing_analysis.confidence = parsed.get("confidence")

        _replace_document_entities(target_document.id, parsed)

        db.session.commit()

        return jsonify({
            "message": "Mevcut belge güncellendi.",
            "document_id": target_document.id,
        }), 200

    # "Yeni kayıt olarak ekle" onayı: istemci duplicate uyarısını gördü ve
    # yine de yeni bir satır istiyor — aşağıdaki hash kontrolünü atlayıp
    # normal akışa devam ediyoruz (aynı file_hash'e sahip iki Document
    # olması kasıtlı olarak sorun değil, bkz. görev talimatı).
    force_new = request.form.get("force_new") == "true"

    if not force_new:
        duplicate = Document.query.filter_by(
            user_id=current_user.id, file_hash=file_hash
        ).first()
        if duplicate:
            duplicate_analysis = DocumentAnalysis.query.filter_by(document_id=duplicate.id).first()
            existing_title = (duplicate_analysis.title if duplicate_analysis else None) or duplicate.filename
            return jsonify({
                "duplicate": True,
                "existing_document_id": duplicate.id,
                "existing_title": existing_title,
                "existing_uploaded_at": duplicate.uploaded_at.isoformat() if duplicate.uploaded_at else None,
            }), 409

    storage_path = f"{current_user.id}/{uuid.uuid4()}_{original_filename}"

    try:
        supabase_client.storage.from_(DOCUMENTS_BUCKET).upload(
            storage_path,
            file_bytes,
            {"content-type": uploaded_file.mimetype},
        )
    except Exception as error:
        return jsonify({"error": "Dosya depolamaya yüklenemedi.", "error_id": log_error("storage:document-upload", error)}), 502

    new_document = Document(
        user_id=current_user.id,
        filename=original_filename,
        storage_path=storage_path,
        file_type=extension,
        file_size=len(file_bytes),
        file_hash=file_hash,
    )
    db.session.add(new_document)
    db.session.flush()

    db.session.add(DocumentText(
        document_id=new_document.id,
        ocr_text=parsed.get("ocr", ""),
        translit_text=parsed.get("translit", ""),
        trans_text=parsed.get("trans", ""),
        trans_modern_text=parsed.get("trans_modern", ""),
        trans_text_en=parsed.get("trans_en", ""),
    ))

    db.session.add(DocumentAnalysis(
        document_id=new_document.id,
        title=parsed.get("title"),
        document_type=parsed.get("document_type"),
        style=parsed.get("style"),
        summary=parsed.get("summary"),
        script_type=parsed.get("script_type"),
        script_purpose=parsed.get("script_purpose"),
        period_estimate=parsed.get("period_estimate"),
        date_hijri=parsed.get("date_hijri"),
        date_gregorian=parsed.get("date_gregorian"),
        notes=parsed.get("notes"),
        confidence=parsed.get("confidence"),
    ))

    _replace_document_entities(new_document.id, parsed)

    db.session.commit()

    return jsonify({
        "message": "Çeviri geçmişinize kaydedildi.",
        "document_id": new_document.id,
    }), 201
if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=5000,
        debug=False,
    )