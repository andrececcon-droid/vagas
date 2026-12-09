"""AGENTE DE BUSCA (pedido do André, 04/12): em vez de só mostrar que deu erro, o robô passa a ter um PARECER por fonte,
com o número de tentativas e de madrugadas, e a procurar de verdade onde ficam as vagas.

Três partes:
  1) cacar()      – numa fonte que abre mas não mostra lista de vagas: testa subdomínios e caminhos de carreira, procura sistemas de
                    recrutamento embutidos na página (Gupy, Workday, Kenoby, Pandapé…) e o endereço de cada sistema pelo nome da empresa;
                    cada endereço aberto é 1 tentativa e só vale se a página fala mesmo de vagas.
  2) classificar_pagina() – reconhece “banco de talentos” (só formulário/e-mail, sem lista pública) em vez de chamar de falha.
  3) parecer()    – junta tudo (resultado de hoje, investigação de endereço morto, tentativas acumuladas) num veredito honesto:
                    lendo vagas · funciona sem vaga hoje · bloqueia o GitHub (precisa do PC) · coberta por API · só banco de talentos ·
                    sistema sem leitor · só login · endereço morto/trocar/apagar · investigando n/60 · sem lista (sugiro excluir ou editar).
Nada é apagado sozinho: o parecer só sugere; quem decide é o André (botões Excluir de vez / Editar endereço)."""
import re
import json
import time
import concurrent.futures as cf
from urllib.parse import urlparse

import descoberta

TENT_MIN = 60          # tentativas antes de sugerir excluir (regra do André: ~60–70 em 2–3 madrugadas)
NOITES_MIN = 3

SUBDOMINIOS = ["carreiras", "vagas", "trabalheconosco", "careers", "jobs", "talentos", "rh"]
CAMINHOS = ["carreiras", "trabalhe-conosco", "trabalhe_conosco", "vagas", "oportunidades", "carreira", "careers", "jobs", "talentos",
            "banco-de-talentos", "area-do-candidato", "trabalhe-na-gente", "faca-parte", "processo-seletivo", "rh/vagas",
            "institucional/trabalhe-conosco", "quem-somos/trabalhe-conosco"]
# sistemas de recrutamento: endereço típico pelo nome da empresa
SISTEMAS = [("gupy", "https://{s}.gupy.io/"), ("solides", "https://{s}.vagas.solides.com.br/"), ("kenoby", "https://{s}.kenoby.com/"),
            ("recrutei", "https://{s}.recrutei.com.br/"), ("inhire", "https://{s}.inhire.app/"), ("abler", "https://{s}.abler.com.br/"),
            ("lever", "https://jobs.lever.co/{s}"), ("greenhouse", "https://boards.greenhouse.io/{s}")]

RE_ATS_HTML = re.compile(
    r"""(?:href|src|action|data-src|data-url)\s*=\s*["']([^"']*(?:gupy\.io|myworkdayjobs\.com|successfactors\.(?:com|eu)|taleo\.net|"""
    r"""oraclecloud\.com/hcmUI|kenoby\.com|pandape\.(?:com|infojobs)|solides\.com\.br|recrutei\.com\.br|abler\.com\.br|inhire\.app|"""
    r"""greenhouse\.io|lever\.co|workable\.com|smartrecruiters\.com|recruitee\.com|teamtailor\.com|bamboohr\.com|jobvite\.com|"""
    r"""selecty\.com\.br|quickin\.io|portaldetalentos\.senior|vagas\.com\.br/empresa|trabalhe-conosco\.[a-z.]+)[^"']*)""", re.I)
RE_BANCO = re.compile(r"banco de talentos|cadastre[- ]?se|cadastre (?:o )?seu curr|envie (?:o )?seu curr|mande (?:o )?seu curr|"
                      r"anexe (?:o )?seu curr|deixe seu curr|encaminhe (?:o )?seu curr|curr[ií]culo para|cadastro de curr", re.I)
RE_MAIL = re.compile(r"""mailto:([^"'?\s>]+)""", re.I)
RE_MAIL_RH = re.compile(r"curr|rh|vaga|selec|recrut|talent|trabalhe|pessoas|gente", re.I)


def classificar_pagina(html):
    """O que a página oferece além de uma lista: sistemas de recrutamento embutidos e/ou só um banco de talentos."""
    html = html or ""
    texto = re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)[\s\S]*?</\1>", " ", html))
    ats = []
    for m in RE_ATS_HTML.finditer(html):
        u = m.group(1)
        if u.startswith("//"):
            u = "https:" + u
        if u.startswith("http") and u not in ats:
            ats.append(u.split("#")[0])
    mails = [m for m in RE_MAIL.findall(html) if RE_MAIL_RH.search(m)]
    form_cv = bool(re.search(r"""type=["']file["']""", html, re.I))
    banco = bool(RE_BANCO.search(texto[:60_000])) and (bool(mails) or form_cv or "banco de talentos" in texto.lower())
    return {"ats": ats[:5], "banco_talentos": banco, "email_rh": mails[:2]}


def _base(url):
    h = urlparse(url if "//" in url else "https://" + url).netloc.lower().split(":")[0]
    h = h[4:] if h.startswith("www.") else h
    return h


def candidatos(url, nome, ats_na_pagina=()):
    """Endereços a testar, do mais provável ao menos: sistemas embutidos na página, caminhos, subdomínios, sistema pelo nome."""
    base = _base(url)
    out = []

    def add(u, por):
        if u and u not in [x[0] for x in out] and u.rstrip("/") != url.rstrip("/"):
            out.append((u, por))
    for u in ats_na_pagina:
        add(u, "sistema embutido na página")
    for s_ in descoberta.slugs(nome)[:1]:                      # sistemas de recrutamento pelo nome da empresa (mais valiosos)
        for sis, mod in SISTEMAS:
            add(mod.format(s=s_), f"{sis} pelo nome da empresa")
    if base and "." in base:
        raiz = ".".join(base.split(".")[-3:]) if base.endswith((".com.br", ".org.br", ".gov.br", ".edu.br")) else ".".join(base.split(".")[-2:])
        for c in CAMINHOS[:8]:
            add(f"https://{base}/{c}", f"caminho /{c}")
        for s_ in SUBDOMINIOS:
            add(f"https://{s_}.{raiz}/", f"subdomínio {s_}.")
        for c in CAMINHOS[8:]:
            add(f"https://{base}/{c}", f"caminho /{c}")
    return out


GENERICAS = {"brasil", "grupo", "talent", "talents", "talentos", "recursos", "humanos", "consultoria", "gestao", "empresa", "vagas", "carreiras",
             "recrutamento", "selecao", "assessoria", "desenvolvimento", "pessoas", "executive", "finders", "porto", "alegre"}
RAIZES_FORNECEDOR = {"abler.com.br", "gupy.io", "kenoby.com", "recrutei.com.br", "solides.com.br", "inhire.app", "lever.co", "greenhouse.io", "talent.com"}


def _tokens(nome):
    t = descoberta.sa(nome)
    return [w for w in re.findall(r"[a-z0-9]{4,}", t) if w not in GENERICAS]


def _mesma_empresa(v, nome, por):
    """Um endereço de sistema de recrutamento achado só pelo nome (ex.: x.gupy.io) só vale se a página citar a empresa: evita pegar a vaga de outra."""
    if "pelo nome da empresa" not in por and "subdomínio" not in por:
        return True
    host = _base(v.get("url", ""))
    if host in RAIZES_FORNECEDOR:                       # página inicial do fornecedor, não da empresa
        return False
    tk = _tokens(nome)
    if not tk:
        return False
    alvo = descoberta.sa((v.get("titulo_pagina") or "") + " " + host)
    return any(w in alvo for w in tk)


def cacar(f, detectar, nivel, orcamento_s=75, max_tent=34, paralelo=6):
    """Procura onde ficam as vagas de uma fonte que abre sem mostrar lista. Devolve {tent, achou:[...], banco, email_rh, ats}."""
    t0 = time.time()
    url = f.get("url", "")
    st, html, final = descoberta._abrir(url, 10)
    info = classificar_pagina(html) if st == 200 else {"ats": [], "banco_talentos": False, "email_rh": []}
    cand = candidatos(final or url, f.get("nome", ""), info["ats"])[:max_tent]
    achou, feitas = [], 0

    def um(par):
        if time.time() - t0 > orcamento_s:
            return None
        u, por = par
        try:
            v = descoberta.verificar(u, detectar, nivel)
        except Exception:  # noqa
            v = None
        return (u, por, v)
    with cf.ThreadPoolExecutor(paralelo) as ex:
        for res in ex.map(um, cand):
            if res is None:
                continue
            feitas += 1
            u, por, v = res
            if v and _mesma_empresa(v, f.get("nome", ""), por) and _base(v.get("url", "")) not in RAIZES_FORNECEDOR:
                v["como"] = por
                achou.append(v)
    achou.sort(key=lambda v: (-len(v.get("cargos_exemplo", [])), 0 if v.get("plataforma") != "site próprio" else 1))
    return {"tent": 1 + feitas, "achou": achou[:4], "banco": info["banco_talentos"], "email_rh": info["email_rh"], "ats": info["ats"],
            "segundos": int(time.time() - t0)}


# --------------------------------------------------------------------------------- livro-razão do agente e parecer
ROTULO = {
    "viva": "Lendo vagas",
    "vazia": "Funciona, sem vaga para o seu perfil hoje",
    "coberta_api": "Bloqueia o GitHub, mas a API oficial cobre a mesma busca",
    "precisa_pc": "Bloqueia o GitHub (precisa do seu PC)",
    "so_banco": "Só banco de talentos (sem lista pública)",
    "sem_leitor": "Sistema que ainda não sei ler",
    "so_login": "Só mostra vagas com login",
    "trocar": "Achei o endereço certo: troque",
    "apagar": "Sugiro excluir",
    "sem_lista": "Sem lista de vagas depois de muitos testes: sugiro excluir ou editar",
    "investigando": "Testando",
}
ORDEM = ["apagar", "sem_lista", "trocar", "precisa_pc", "sem_leitor", "so_banco", "so_login", "investigando", "coberta_api", "vazia", "viva"]


def atualizar(L, resultado, dia, profundo):
    """Soma as tentativas de hoje por fonte (dados/agente.json). Cada abertura/modo/endereço testado conta 1."""
    import descoberta
    for m in L.values():   # endereços "achados" antes de 05/12 em plataformas curinga eram falsos: limpa e confere de novo
        if isinstance(m, dict) and m.get("achou") and not m.get("achou_v2") and descoberta.eh_curinga(m["achou"]):
            m["achou"] = None
    for r in resultado:
        st = r.get("status", "")
        if st.startswith(("Não rodou", "Pausada")):
            continue
        m = L.setdefault(r["nome"], {"primeira": dia, "tentativas": 0, "noites": [], "banco": 0, "banco_dias": [], "ats": [], "achou": None,
                                     "rodadas": 0, "email_rh": []})
        m["rodadas"] += 1
        m["tentativas"] += 1 + len((r.get("obs") or {}).get("eventos") or [])
        c = r.get("caca")
        if c:
            m["tentativas"] += c.get("tent", 0)
            if c.get("banco") and dia not in m["banco_dias"]:
                m["banco_dias"] = (m["banco_dias"] + [dia])[-10:]
                m["banco"] = len(m["banco_dias"])
            for u in c.get("ats", []):
                if u not in m["ats"]:
                    m["ats"] = (m["ats"] + [u])[-4:]
            for e in c.get("email_rh", []):
                if e not in m["email_rh"]:
                    m["email_rh"] = (m["email_rh"] + [e])[-2:]
            if c.get("achou"):
                m["achou"] = c["achou"][0]["url"]
                m["achou_v2"] = True
        if r.get("url_alternativa"):
            m["achou"] = r["url_alternativa"]
            m["achou_v2"] = True
        if profundo and dia not in m["noites"]:
            m["noites"] = (m["noites"] + [dia])[-30:]
        m["ultimo"] = dia
    return L


FAMILIAS_API = ("adzuna", "jooble", "careerjet")


def _achou_serve(r, achou):
    """Descarta 'endereço novo' que não serve: fonte de agregador, site do próprio fornecedor (abler, gupy...), mesmo site da fonte, ou post de blog datado."""
    from urllib.parse import urlparse
    if r.get("grupo") == "Agregador":
        return False
    h = urlparse(achou).netloc.lower().replace("www.", "")
    if any(h == x or h.endswith("." + x) for x in RAIZES_FORNECEDOR):
        return False
    return not re.search(r"/20\d\d/\d\d/", achou)


def parecer(r, m, inv, api_ok):
    """Veredito honesto de uma fonte. r = resultado de hoje, m = livro do agente, inv = veredito da investigação de endereço (ou None)."""
    st, det = r.get("status", ""), (r.get("detalhe") or "")
    nome = r.get("nome", "")
    tent = (m or {}).get("tentativas", 0) + (inv or {}).get("tentativas", 0)
    noites = max(len((m or {}).get("noites", [])), (inv or {}).get("noites", 0))
    plat = r.get("plataforma") or ""
    if st.startswith("OK") or st.startswith("Carregou, vagas") or st.startswith("Carregou, só vagas"):
        return "viva", f"Lê a lista e achou vagas; {r.get('vagas', 0)} compatível(is) hoje", None, tent, noites
    if st.startswith("Carregou, sem vaga compatível"):
        return "vazia", "A lista abre e foi lida; hoje não há vaga para o seu perfil", None, tent, noites
    if st.startswith("Abriu a página, mas sem") and r.get("estado_pagina") == "vazia":
        return "vazia", "O próprio site diz que não há vagas agora", None, tent, noites
    bloqueio = ("HTTP 403" in det or "HTTP 401" in det or "HTTP 429" in det or plat == "cloudflare_desafio")
    if bloqueio and (r.get("status") == "Falhou" or plat == "cloudflare_desafio"):
        if api_ok and nome.lower().startswith(FAMILIAS_API):
            return "coberta_api", "O site bloqueia o IP do GitHub, mas a API oficial já traz essa busca", None, tent, noites
        return "precisa_pc", "O site bloqueia o IP do GitHub (HTTP 403/Cloudflare): só o seu PC (coletor local) ou uma API oficial lê", None, tent, noites
    if inv and st == "Falhou":
        cat = inv.get("cat")
        ti, ni = inv.get("tentativas", tent), inv.get("noites", noites)
        if cat == "apagar":
            return cat, inv.get("veredito", ""), None, ti, ni
        if cat == "trocar":
            return cat, inv.get("veredito", ""), (inv.get("proprios") or [None])[0], ti, ni
        if cat == "bloqueada":
            return "precisa_pc", "O site existe mas bloqueia o robô: só o seu PC ou um alerta por e-mail cobre", None, ti, ni
        if cat == "investigando":
            return "investigando", inv.get("veredito", ""), None, ti, ni
    if st.startswith("Não lida"):
        return "so_login", "Só mostra as vagas depois do login: cobrir com alerta por e-mail", None, tent, noites
    if st.startswith("Carregou sem lista") and r.get("estado_pagina") == "login":
        return "so_login", "A página pede login para mostrar as vagas", None, tent, noites
    if (m or {}).get("achou") and (m["achou"] or "").rstrip("/") != (r.get("url") or "").rstrip("/") and _achou_serve(r, m["achou"]):
        return "trocar", "Achei onde ficam as vagas: use o endereço novo", m["achou"], tent, noites
    if st.startswith(("Não achou a lista", "Carregou sem lista", "Abriu a página, mas sem")):
        if plat and plat not in ("cloudflare_desafio", "hays_gcj") and not r.get("leitor"):
            return "sem_leitor", f"Usa o sistema {plat}, que ainda não sei ler: vou aprender", None, tent, noites
        if (m or {}).get("banco", 0) >= 2:
            em = ", ".join((m or {}).get("email_rh", [])[:1])
            return "so_banco", "Só tem banco de talentos (formulário/e-mail), sem lista pública de vagas" + (f" · {em}" if em else ""), None, tent, noites
        if tent >= TENT_MIN and noites >= NOITES_MIN:
            return "sem_lista", f"Depois de {tent} tentativas em {noites} madrugadas não achei lista de vagas: sugiro excluir ou editar o endereço", None, tent, noites
        return "investigando", f"Procurando a lista: {min(tent, TENT_MIN)}/{TENT_MIN} tentativas · {min(noites, NOITES_MIN)}/{NOITES_MIN} madrugadas", None, tent, noites
    if st == "Falhou":
        return "investigando", f"Falhou hoje: {min(tent, TENT_MIN)}/{TENT_MIN} tentativas · {min(noites, NOITES_MIN)}/{NOITES_MIN} madrugadas", None, tent, noites
    return "investigando", st[:80] or "Sem resultado", None, tent, noites


def resumo(resultado, L, inv_lista, api_ok):
    """Bloco da Auditoria: um parecer por fonte + contagens + tentativas totais."""
    inv = {x["nome"]: x for x in (inv_lista or [])}
    lista, cont = [], {}
    for r in resultado:
        if r.get("status", "").startswith("Não rodou"):
            continue
        cod, txt, novo, tent, noites = parecer(r, L.get(r["nome"]), inv.get(r["nome"]), api_ok)
        cont[cod] = cont.get(cod, 0) + 1
        lista.append({"nome": r["nome"], "url": r.get("url", ""), "grupo": r.get("grupo", ""), "cod": cod, "texto": txt, "tentativas": tent,
                      "noites": noites, "novo_endereco": novo, "plataforma": r.get("plataforma") or "",
                      "vagas": r.get("vagas", 0)})
    lista.sort(key=lambda x: (ORDEM.index(x["cod"]), -x["tentativas"], x["nome"]))
    total = sum(x["tentativas"] for x in lista)
    return {"lista": lista, "contagem": cont, "tentativas_total": total, "fontes": len(lista), "rotulo": ROTULO,
            "regra": f"Só sugiro excluir depois de {TENT_MIN}+ tentativas em {NOITES_MIN}+ madrugadas"}
