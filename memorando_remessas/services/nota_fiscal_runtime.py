"""Optional HML fast path; no fiscal data in logs or external cache."""
import os
import time
import logging
from contextvars import ContextVar
from contextlib import contextmanager
from collections import OrderedDict
from copy import deepcopy
from threading import Lock
from hashlib import sha256

LOG = logging.getLogger('gunicorn.error')
_budget = ContextVar('invoice_ocr_budget', default=None)
_cache = OrderedDict()
_lock = Lock()

def fast_enabled():
    return os.getenv('INVOICE_FAST_MODE', '').lower().strip() in ('1','true','yes')

def setting(name, default, lo, hi):
    try: return min(hi, max(lo, int(os.getenv(name, str(default)))))
    except ValueError: return default

@contextmanager
def ocr_budget():
    state = {'end':time.monotonic()+setting('INVOICE_OCR_BUDGET', 24, 5, 120), 'calls':0, 'limited':False} if fast_enabled() else None
    token = _budget.set(state)
    try: yield state
    finally: _budget.reset(token)

def ocr(image, *args, **kwargs):
    import pytesseract
    state = _budget.get()
    if state is None:
        return pytesseract.image_to_string(image,*args,**kwargs)
    remaining = state['end'] - time.monotonic()
    if remaining <= .2:
        state['limited'] = True
        return ''
    timeout = min(remaining, setting('INVOICE_OCR_PASS_TIMEOUT', 10, 2, 30), kwargs.get('timeout') or 999)
    kwargs['timeout'] = timeout
    state['calls'] += 1
    try:
        return pytesseract.image_to_string(image,*args,**kwargs)
    except RuntimeError as exc:
        if 'timeout' not in str(exc).lower(): raise
        state['limited'] = True
        return ''

def cache_key(upload, scope):
    if not fast_enabled() or scope is None or not setting('INVOICE_CACHE_SECONDS',300,0,1800): return None
    upload.seek(0)
    try:
        data = upload.read(10*1024*1024+1)
        if len(data)>10*1024*1024: return None
        return (str(scope), upload.name.rsplit('.',1)[-1].lower(), sha256(data).hexdigest(), os.getenv('INVOICE_OLLAMA_MODEL','qwen3-vl:2b-instruct'), os.getenv('INVOICE_OCR_BUDGET','24'), os.getenv('INVOICE_OCR_PASS_TIMEOUT','10'), os.getenv('INVOICE_OLLAMA_TEXT_FIRST','0'), os.getenv('INVOICE_OLLAMA_VISION_ENABLED','1'), os.getenv('INVOICE_OLLAMA_IMAGE_SIZE','1280'), os.getenv('INVOICE_OLLAMA_CONTEXT','6144'), 'focused-v6-danfe-revisao')
    finally: upload.seek(0)

def cache_get(key):
    if key is None: return None
    with _lock:
        entry = _cache.get(key)
        if entry is None: return None
        if entry[0] <= time.monotonic():
            _cache.pop(key,None); return None
        _cache.move_to_end(key)
        return deepcopy(entry[1])

def cache_put(key, value):
    if key is None: return
    with _lock:
        now=time.monotonic()
        for k in list(_cache):
            if _cache[k][0]<=now: _cache.pop(k,None)
        _cache[key]=(now+setting('INVOICE_CACHE_SECONDS',300,0,1800),deepcopy(value))
        _cache.move_to_end(key)
        while len(_cache)>128: _cache.popitem(last=False)
