"""DESCOBERTA DE NOVOS SITES DE VAGAS (pedido do André, 03/12): toda madrugada profunda o robô sugere sites onde há mais
oportunidades — páginas de carreira de empresas e portais — SEM adicionar nada sozinho. Fontes de ideias:
  1) empresas vistas nas vagas que já passaram pelo painel (Gupy, Senior, e-mails, outras fontes) e ainda sem página própria na busca;
  2) o que a pesquisa na web responde para buscas do tipo “trabalhe conosco financeiro Porto Alegre”.
Cada candidato é aberto e só vira sugestão se a página existe e fala de vagas. A decisão (adicionar ou recusar) é do André."""
import re
import json
import unicodedata
import datetime as dt
import concurrent.futures as cf
from urllib.parse import urlparse

import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
LEGAIS = {"ltda", "sa", "s", "a", "eireli", "me", "epp", "cia", "companhia", "grupo", "industria", "industrias", "comercio", "comercial", "e", "de", "do",
          "da", "dos", "das", "brasil", "servicos", "participacoes", "holding", "associacao", "sociedade", "empresa", "company", "confidencial", "rs"}
SINAIS = re.compile(r"\bvagas?\b|carreiras?|trabalhe conosco|trabalhe na|oportunidades|processo seletivo|banco de talentos", re.I)
NEGATIVO = re.compile(r"\b404\b|n[aã]o encontrad|page not found|p[aá]gina n[aã]o (?:existe|encontrada)|dom[ií]nio.{0,20}(?:venda|expirou)|em constru[cç][aã]o|coming soon", re.I)
BUSCAS = [
    "trabalhe conosco vagas financeiro Porto Alegre empresa",
    "carreiras vagas controladoria Porto Alegre empresa",
    "vagas administrativo financeiro Grande Porto Alegre trabalhe conosco",
    "página de carreiras empresa Canoas Novo Hamburgo vagas financeiro",
    "oportunidades gerente financeiro Rio Grande do Sul empresa site carreira",
    "portal de vagas empresa Porto Alegre coordenador administrativo",
    "banco de talentos empresa Porto Alegre financeiro",
    "trabalhe conosco indústria São Leopoldo Gravataí vagas administrativo",
]


def sa(s):
    return "".join(c for c in unicodedata.normalize("NFD", str(s or "").lower()) if unicodedata.category(c) != "Mn")


def slugs(nome):
    """Variações plausíveis do endereço de uma empresa: 'Piccadilly Company' -> piccadilly, piccadillycompany."""
    t = [w for w in re.findall(r"[a-z0-9]+", sa(nome)) if w not in LEGAIS]
    if not t:
        return []
    out = []
    for s in ("".join(t), t[0] if len(t[0]) >= 5 else ""):
        if s and 3 <= len(s) <= 30 and s not in out:
            out.append(s)
    return out[:2]


def _abrir(u, t=8):
    try:
        r = requests.get(u, headers={"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9"}, timeout=t, allow_redirects=True)
        return r.status_code, r.text[:300_000], r.url
    except Exception:  # noqa
        return 0, "", u


# Plataformas que respondem "200" para QUALQUER subdomínio (ex.: banrisul.vagas.solides.com.br abre uma página
# genérica mesmo sem a empresa existir lá). Antes de aceitar um endereço nelas, comparamos com um nome inventado.
CURINGA = ("vagas.solides.com.br", "gupy.io", "kenoby.com", "pandape.infojobs.com.br", "recrutei.com.br",
           "selecty.com.br", "abler.com.br", "inhire.app", "quickin.io", "breezy.hr", "recruitee.com")
_BASE = {}


def eh_curinga(u):
    h = urlparse(u or "").netloc.lower().split(":")[0]
    return any(h.endswith("." + d) for d in CURINGA)


def _texto_sem(html, slug):
    t = re.sub(r"<(script|style)[\s\S]*?</\1>", " ", html, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    if slug:
        t = re.sub(re.escape(slug), "#", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip()[:6000]


def _parece_generica(final, html):
    """True se a página é igual à de um subdomínio inventado na mesma plataforma (empresa não existe lá)."""
    h = urlparse(final).netloc.lower().split(":")[0]
    dom = next((d for d in CURINGA if h.endswith("." + d)), None)
    if not dom:
        return False
    slug = h[: -len(dom) - 1].split(".")[-1]
    if dom not in _BASE:
        st, hb, fb = _abrir(f"https://zzqx-naoexiste-7391.{dom}/")
        _BASE[dom] = _texto_sem(hb, "zzqx-naoexiste-7391") if st == 200 and len(hb) >= 800 else None
    base = _BASE[dom]
    if base is None:
        return False
    import difflib
    a = _texto_sem(html, slug)
    return difflib.SequenceMatcher(None, a[:4000], base[:4000]).ratio() > 0.9


def verificar(u, detectar, nivel):
    """Abre o endereço e confere se é mesmo uma página de vagas. Devolve dict da sugestão ou None."""
    st, html, final = _abrir(u)
    if st != 200 or len(html) < 800:
        return None
    if eh_curinga(final) and _parece_generica(final, html):
        return None   # página genérica da plataforma: a empresa não tem portal lá
    titulo = re.sub(r"\s+", " ", (re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I) or [None, ""])[1]).strip()[:120]
    texto = re.sub(r"\s+", " ", re.sub(r"<(script|style)[\s\S]*?</\1>", " ", html))
    texto = re.sub(r"<[^>]+>", " ", texto)
    if NEGATIVO.search(titulo) or not SINAIS.search(texto[:30_000] + " " + titulo):
        return None
    plat, _ = detectar(final, html)
    cargos = []
    for m in re.finditer(r"<a\b[^>]*>(.{6,90}?)</a>", html, re.S | re.I):
        t = re.sub(r"<[^>]+>|\s+", " ", m.group(1)).strip()
        if t and nivel(t) and t not in cargos:
            cargos.append(t)
        if len(cargos) >= 3:
            break
    return {"url": final.split("#")[0], "titulo_pagina": titulo, "plataforma": plat or "site próprio", "cargos_exemplo": cargos, "conferida_v2": True}


def _candidatos(slug):
    return [("gupy", f"https://{slug}.gupy.io/"), ("solides", f"https://{slug}.vagas.solides.com.br/"),
            ("site", f"https://www.{slug}.com.br/trabalhe-conosco"), ("site", f"https://www.{slug}.com.br/carreiras"),
            ("site", f"https://www.{slug}.com.br/vagas"), ("site", f"https://{slug}.com.br/carreiras"), ("site", f"https://www.{slug}.com.br/trabalhe-conosco/")]


def _testar_empresa(emp, detectar, nivel):
    for s in slugs(emp):
        for _tipo, u in _candidatos(s):
            v = verificar(u, detectar, nivel)
            if v:
                v["nome"] = emp
                v["origem"] = f"empresa vista nas vagas: {emp}"
                return v
    return None


def _host(u):
    return urlparse(u).netloc.lower().replace("www.", "")


def descobrir(fontes, empresas, tratadas, estado_path, detectar, nivel, busca_web, hoje=None, max_novas=10, max_empresas=45, max_buscas=4):
    """Devolve (resumo, lista de sugestões pendentes). Grava dados/sugestoes.json em estado_path."""
    hoje = hoje or dt.date.today().isoformat()
    try:
        est = json.loads(estado_path.read_text("utf-8")) if estado_path.exists() else {}
    except Exception:  # noqa
        est = {}
    lista, tentadas = est.get("lista", []), est.get("tentadas", {})
    hosts_busca = {_host(f.get("url", "")) for f in fontes if f.get("url")}
    nomes_busca = {sa(f.get("nome", "")) for f in fontes}
    trat = {x["url"].lower().rstrip("/") for x in tratadas if x.get("url")}
    ja = {x["url"].lower().rstrip("/") for x in lista}

    def ok_novo(u):
        h = _host(u)
        return h and h not in hosts_busca and u.lower().rstrip("/") not in trat and u.lower().rstrip("/") not in ja

    lista = [x for x in lista if x["url"].lower().rstrip("/") not in trat and _host(x["url"]) not in hosts_busca
             and not (eh_curinga(x["url"]) and not x.get("conferida_v2"))]
    novas, cand = [], []
    # 1) empresas vistas nas vagas
    for emp in empresas:
        sl = slugs(emp)
        if not sl or sa(emp) in nomes_busca or any(s in h for s in sl for h in hosts_busca):
            continue
        if tentadas.get(sl[0], "") > (dt.date.fromisoformat(hoje) - dt.timedelta(days=21)).isoformat():
            continue
        cand.append((emp, sl[0]))
        if len(cand) >= max_empresas:
            break
    testadas = 0
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for (emp, s), v in zip(cand, ex.map(lambda c: _testar_empresa(c[0], detectar, nivel), cand)):
            testadas += 1
            tentadas[s] = hoje
            if v and ok_novo(v["url"]) and len(novas) < max_novas:
                v["visto_em"] = hoje
                novas.append(v)
    # 2) pesquisa na web
    feitas = respondidas = 0
    for q in BUSCAS[(dt.date.fromisoformat(hoje).toordinal() % 2)::2][:max_buscas]:
        feitas += 1
        try:
            urls = busca_web(q, None, 8)
        except Exception:  # noqa
            urls = []
        if urls:
            respondidas += 1
        for u in urls:
            if not ok_novo(u) or len(novas) >= max_novas + 4:
                continue
            v = verificar(u, detectar, nivel)
            if v and ok_novo(v["url"]) and _host(v["url"]) not in {_host(x["url"]) for x in novas}:
                nm = (v["titulo_pagina"].split("|")[-1] if "|" in v["titulo_pagina"] else v["titulo_pagina"].split(" - ")[0]).strip()
                if not nm or re.fullmatch(r"(?i)(vagas?|carreiras?|trabalhe conosco|oportunidades|home|p[aá]gina inicial)", nm):
                    nm = _host(v["url"]).split(".")[0].capitalize()
                v["nome"] = nm[:60]
                v["origem"] = f"pesquisa na web: “{q}”"
                v["visto_em"] = hoje
                novas.append(v)
    lista = (lista + novas)[-60:]
    est = {"lista": lista, "tentadas": {k: v for k, v in tentadas.items() if v >= (dt.date.fromisoformat(hoje) - dt.timedelta(days=60)).isoformat()}}
    estado_path.parent.mkdir(exist_ok=True)
    estado_path.write_text(json.dumps(est, ensure_ascii=False, indent=1), "utf-8")
    return {"empresas_testadas": testadas, "buscas_feitas": feitas, "buscas_responderam": respondidas, "novas": len(novas), "pendentes": len(lista)}, lista
