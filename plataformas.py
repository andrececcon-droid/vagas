"""Plataformas de recrutamento com API pública (sem senha): Greenhouse, Lever, Recruitee, Quickin e o MCP público da Solides.

Como funciona:
 1. Descobre sozinho as empresas: abre as páginas das fontes de fontes.json e procura endereços de Greenhouse, Lever,
    Recruitee e Quickin embutidos nelas. O que achar fica em dados/plataformas.json (refeito a cada 7 dias).
    Você também pode listar empresas à mão em plataformas.json na raiz (veja plataformas.exemplo.json).
 2. Lê a lista de vagas de cada empresa pela API pública da plataforma.
 3. Pergunta ao MCP público da Solides (https://mcp.solides.com.br/ats/candidate), descobrindo sozinho as ferramentas.
 Pandapé e Recrutei (portal) não têm API pública documentada: continuam sendo lidos como página pelo robô principal.
"""
import json, re, datetime as dt, concurrent.futures as cf
from pathlib import Path
import requests

RAIZ = Path(__file__).parent
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
MCP_SOLIDES = "https://mcp.solides.com.br/ats/candidate"
TERMOS = ["gerente administrativo financeiro", "gerente financeiro", "controller", "coordenador financeiro",
          "analista financeiro", "controladoria", "fp&a", "diretor financeiro", "cfo"]
RE_ATS = {
    "greenhouse": re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_\-]{2,50})"
                             r"|boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_\-]{2,50})"),
    "lever": re.compile(r"jobs\.(eu\.)?lever\.co/([A-Za-z0-9_\-\.]{2,50})"),
    "recruitee": re.compile(r"https?://([a-z0-9\-]{2,40})\.recruitee\.com"),
    "quickin": re.compile(r"api\.quickin\.io/public/([a-f0-9]{24})"),
}
IGNORAR = {"embed", "api", "www", "jobs", "careers", "boards"}


def _get(url, **kw):
    return requests.get(url, headers={"User-Agent": UA, "Accept": "application/json"}, timeout=kw.pop("timeout", 25), **kw)


# ---------------------------------------------------------------- descoberta de empresas
def _ler_json(p, padrao):
    try:
        return json.loads(Path(p).read_text("utf-8"))
    except Exception:
        return padrao


def descobrir(urls):
    """Procura Greenhouse/Lever/Recruitee/Quickin nas páginas das fontes. Devolve {plataforma: [tokens]}."""
    achados = {k: set() for k in RE_ATS}

    def ler(u):
        try:
            r = requests.get(u, headers={"User-Agent": UA}, timeout=12)
            return r.text[:600_000] if r.status_code == 200 else ""
        except Exception:
            return ""
    with cf.ThreadPoolExecutor(max_workers=16) as ex:
        for html in ex.map(ler, urls):
            for plat, rx in RE_ATS.items():
                for m in rx.finditer(html):
                    if plat == "lever":
                        tok = ("eu:" if m.group(1) else "") + m.group(2)
                    else:
                        tok = next((g for g in m.groups() if g), "")
                    if tok and tok.split(":")[-1].lower() not in IGNORAR:
                        achados[plat].add(tok)
    return {k: sorted(v) for k, v in achados.items()}


def empresas(urls):
    """Junta: lista manual (plataformas.json) + descobertas (dados/plataformas.json, refeito a cada 7 dias)."""
    cache_p = RAIZ / "dados" / "plataformas.json"
    cache = _ler_json(cache_p, {})
    hoje = dt.date.today()
    try:
        velho = (hoje - dt.date.fromisoformat(cache.get("descoberta_em", "2000-01-01"))).days >= 7
    except Exception:
        velho = True
    if velho and urls:
        cache = {**descobrir(urls), "descoberta_em": hoje.isoformat()}
        cache_p.parent.mkdir(exist_ok=True)
        cache_p.write_text(json.dumps(cache, ensure_ascii=False, indent=1), "utf-8")
    manual = _ler_json(RAIZ / "plataformas.json", {})
    out = {}
    for plat in RE_ATS:
        out[plat] = sorted(set(cache.get(plat, [])) | set(manual.get(plat, [])))
    return out


# ---------------------------------------------------------------- leitores (cada um devolve lista de dicts brutos padronizados)
def _gh(tok):
    d = _get(f"https://boards-api.greenhouse.io/v1/boards/{tok}/jobs", params={"content": "true"}).json()
    return [{"titulo": j.get("title", ""), "url": j.get("absolute_url", ""), "local": (j.get("location") or {}).get("name", ""),
             "desc": re.sub(r"<[^>]+>", " ", j.get("content", "") or "")[:3000], "data": (j.get("updated_at") or "")[:10],
             "empresa": tok} for j in d.get("jobs", [])]


def _lever(tok):
    eu = tok.startswith("eu:")
    site = tok.split(":")[-1]
    base = "https://api.eu.lever.co" if eu else "https://api.lever.co"
    d = _get(f"{base}/v0/postings/{site}", params={"mode": "json"}).json()
    out = []
    for j in d if isinstance(d, list) else []:
        cat = j.get("categories") or {}
        ms = j.get("createdAt")
        out.append({"titulo": j.get("text", ""), "url": j.get("hostedUrl", ""),
                    "local": (cat.get("location") or "") + (" remoto" if j.get("workplaceType") == "remote" else ""),
                    "desc": (j.get("descriptionPlain") or "")[:3000],
                    "data": dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).date().isoformat() if ms else "",
                    "empresa": site})
    return out


def _recruitee(tok):
    d = _get(f"https://{tok}.recruitee.com/api/offers/").json()
    return [{"titulo": j.get("title", ""), "url": j.get("careers_url", ""),
             "local": " / ".join(x for x in (j.get("city"), j.get("state_name") or j.get("state_code"), j.get("country")) if x)
                      + (" remoto" if j.get("remote") else ""),
             "desc": re.sub(r"<[^>]+>", " ", j.get("description", "") or "")[:3000], "data": (j.get("published_at") or "")[:10],
             "empresa": j.get("company_name") or tok} for j in d.get("offers", [])]


def _quickin(tok):
    d = _get(f"https://api.quickin.io/public/{tok}/jobs", params={"sort": "-created_at"}).json()
    lista = d.get("docs") if isinstance(d, dict) else d
    return [{"titulo": j.get("title", ""), "url": j.get("career_url", ""), "local": " / ".join(x for x in (j.get("city"), j.get("region")) if x),
             "desc": re.sub(r"<[^>]+>", " ", (j.get("description") or "") + " " + (j.get("requirements") or ""))[:3000]
                     + (f" Salário R$ {j['remuneration']}" if j.get("remuneration") else ""),
             "data": (j.get("created_at") or "")[:10], "empresa": tok} for j in (lista or [])]


LEITORES = {"greenhouse": _gh, "lever": _lever, "recruitee": _recruitee, "quickin": _quickin}


# ---------------------------------------------------------------- Solides (MCP público)
def _mcp(sess, corpo, sid):
    h = {"User-Agent": UA, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if sid:
        h["Mcp-Session-Id"] = sid
    r = sess.post(MCP_SOLIDES, data=json.dumps(corpo), headers=h, timeout=40)
    r.raise_for_status()
    txt = r.text
    if "data:" in txt and not txt.lstrip().startswith("{"):
        blocos = [l[5:].strip() for l in txt.splitlines() if l.startswith("data:")]
        txt = blocos[-1] if blocos else "{}"
    return (json.loads(txt) if txt.strip() else {}), r.headers.get("Mcp-Session-Id") or sid


def _args(schema, termo):
    """Monta os argumentos da ferramenta olhando o schema (nomes dos campos), sem conhecer a ferramenta de antemão."""
    props = (schema or {}).get("properties", {})
    a = {}
    for nome, p in props.items():
        n = nome.lower()
        if re.search(r"query|termo|keyword|search|busca|cargo|title|titulo|job|vaga|texto|q$", n) and p.get("type", "string") == "string":
            a[nome] = termo
        elif re.search(r"cidade|city|local|location", n) and p.get("type", "string") == "string":
            a[nome] = "Porto Alegre"
        elif re.search(r"estado|state|uf", n) and p.get("type", "string") == "string":
            a[nome] = "RS"
        elif re.search(r"limit|size|per_?page|quantidade|max", n):
            a[nome] = 50
    for nome in (schema or {}).get("required", []):
        a.setdefault(nome, termo)
    return a


def solides(vagas_do_json):
    sess, sid = requests.Session(), None
    r, sid = _mcp(sess, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "robo-vagas", "version": "1"}}}, sid)
    try:
        _mcp(sess, {"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
    except Exception:
        pass
    ferr = _mcp(sess, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, sid)[0].get("result", {}).get("tools", [])
    busca = [t for t in ferr if re.search(r"search|buscar|list|vaga|job", t.get("name", ""), re.I)
             and not re.search(r"apply|candidat|cadastr|inscre", t.get("name", ""), re.I)]
    saida, nid = [], 10
    for t in busca[:3]:
        for termo in TERMOS[:6]:
            nid += 1
            r2 = _mcp(sess, {"jsonrpc": "2.0", "id": nid, "method": "tools/call",
                             "params": {"name": t["name"], "arguments": _args(t.get("inputSchema"), termo)}}, sid)[0]
            for c in (r2.get("result", {}).get("content") or []):
                try:
                    obj = json.loads(c.get("text", ""))
                except Exception:
                    continue
                tmp = []
                vagas_do_json(obj, tmp)
                saida += [{"titulo": v["titulo"], "url": v["link"], "local": v["local"], "desc": "", "data": "", "empresa": ""} for v in tmp if v["link"].startswith("http")]
    return saida, [t.get("name") for t in ferr]


# ---------------------------------------------------------------- função principal (mesma forma de gupy())
def buscar(h, urls_fontes):
    """h = ajudantes do robô: nivel, detectar_local, vagas_do_json. Devolve (n, vagas, erro, info)."""
    achadas, erros, resumo = {}, [], []

    def aceitar(raw, plataforma, global_):
        n = h["nivel"](raw["titulo"])
        if not n or not raw["url"]:
            return
        loc, reg = h["detectar_local"](raw["local"] + " " + raw["desc"][:300], raw["titulo"])
        if global_ and reg not in ("poa", "rs", "remoto"):
            return                                     # plataformas globais: só o que é do RS ou remoto
        if reg == "remoto" and global_ and not re.search(r"brasil|brazil|latam|am[ée]rica latina", (raw["local"] + raw["desc"][:500]).lower()):
            return
        pub = raw.get("data") or None
        achadas[raw["url"]] = {"titulo": raw["titulo"], "empresa": raw.get("empresa", ""), "url": raw["url"], "nivel": n,
                               "data_iso": pub, "data": (pub[8:10] + "/" + pub[5:7] + "/" + pub[:4]) if pub else None,
                               "local": loc or raw["local"], "regiao": reg, "verificada": True, "descricao": raw["desc"],
                               "plataforma": plataforma}

    try:
        emp = empresas(urls_fontes)
    except Exception as e:  # noqa
        emp, erros = {k: [] for k in RE_ATS}, [f"descoberta: {str(e)[:60]}"]
    for plat, tokens in emp.items():
        ok = falhas = 0
        for tok in tokens:
            try:
                for raw in LEITORES[plat](tok):
                    aceitar(raw, plat, True)
                ok += 1
            except Exception as e:  # noqa
                falhas += 1
                erros.append(f"{plat}/{tok}: {str(e)[:40]}")
        resumo.append(f"{plat}: {len(tokens)} empresas ({ok} lidas)")
    try:
        brutos, ferr = solides(h["vagas_do_json"])
        for raw in brutos:
            aceitar(raw, "solides", False)
        resumo.append(f"Solides MCP: {len(ferr)} ferramentas, {len(brutos)} vagas")
    except Exception as e:  # noqa
        erros.append(f"Solides MCP: {str(e)[:60]}")
        resumo.append("Solides MCP: indisponível")
    erro = "; ".join(erros[:6])[:220] if erros and not achadas else None
    return len(achadas), list(achadas.values()), erro, " · ".join(resumo)
