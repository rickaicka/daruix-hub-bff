"""Bounded structured Ollama transport. No proxy, redirects or public endpoints."""
import json
from urllib.request import Request, ProxyHandler, HTTPRedirectHandler, build_opener

ALLOWED_ENDPOINTS = frozenset(('http://host.docker.internal:11434', 'http://127.0.0.1:11434', 'http://localhost:11434', 'http://100.91.222.100:11434'))
ALLOWED_MODELS = frozenset(('qwen3-vl:2b-instruct', 'qwen3-vl:4b-instruct'))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def chat_json(*, endpoint, model, messages, schema, timeout, keep_alive, options):
    endpoint = endpoint.rstrip('/')
    if endpoint not in ALLOWED_ENDPOINTS:
        raise ValueError('Endpoint Ollama não autorizado')
    if model not in ALLOWED_MODELS:
        raise ValueError('Modelo não permitido')
    body = {'model': model, 'stream': False, 'format': schema,
            'keep_alive': keep_alive, 'options': options, 'messages': messages}
    req = Request(endpoint + '/api/chat', data=json.dumps(body).encode('utf-8'),
                  headers={'Content-Type': 'application/json'}, method='POST')
    with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=timeout) as response:
        raw = response.read(256 * 1024 + 1)
    if len(raw) > 256 * 1024:
        raise ValueError('Resposta excessiva')
    envelope = json.loads(raw)
    if envelope.get('done') is not True or envelope.get('done_reason') == 'length':
        raise ValueError('Resposta incompleta')
    data = json.loads(envelope['message']['content'])
    if not isinstance(data, dict):
        raise ValueError('Resposta inválida')
    return data
