"""BUSCA ABERTA NA WEB: procura vagas no DuckDuckGo, Bing e Google (sem chave), na região do André, a partir do perfil.json.
Diferente do resto do robô, aqui NÃO existe lista de sites: a vaga pode estar em qualquer lugar da internet.
- Consultas montadas com CARGOS do currículo × cidades da Grande POA, e com COMPETÊNCIAS (fluxo de caixa, conciliação, FP&A...) × cargo.
- Cada consulta tem placar (dados/busca_aberta.json): as que trazem vagas boas sobem, as que só dão ruído são trocadas por variações novas.
- Só aceita página que seja UM anúncio de vaga (dado estruturado JobPosting, ou título de cargo do perfil + botão/texto de candidatura),
  do RS ou remoto, não encerrada, fora dos sites bloqueados/spam. Nada de LinkedIn/Indeed/Infojobs/Catho aqui.
- Se o buscador bloquear o IP do GitHub, isso fica registrado como "bloqueado" (nunca como "sem vagas")."""
import json
import re
import time
import random
import hashlib
from pathlib import Path
from urllib.parse import urlparse

CIDADES = ["Porto Alegre", "Canoas", "Gravataí", "Cachoeirinha", "São Leopoldo", "Novo Hamburgo", "Viamão", "Alvorada", "Guaíba",
           "Esteio", "Sapucaia do Sul", "Sapiranga", "Eldorado do Sul", "Rio Grande do Sul"]
MODELOS_CARGO = ["vaga {c} {l}", "{c} {l} processo seletivo", "estamos contratando {c} {l}", "{c} {l} candidatar-se"]
MODELOS_COMP = ["vaga {c} {k} {l}", "{c} experiência em {k} {l}", "contratando {c} {k} {l}"]
CARGOS_BASE_COMP = ["analista financeiro", "coordenador financeiro", "gerente financeiro", "analista de controladoria", "analista fp&a"]
MOTORES = ["ddg", "bing", "google"]
# PARTE A: sistemas de recrutamento onde as empresas hospedam a página de carreira. Procurar AQUI (e não nos portais) acha a vaga real.
ATS = {"Gupy": "gupy.io", "Solides": "vagas.solides.com.br", "Kenoby": "kenoby.com", "Inhire": "inhire.app", "Abler": "abler.com.br",
       "Recrutei": "recrutei.com.br", "Pandapé": "pandape.com.br", "Workday": "myworkdayjobs.com", "Greenhouse": "greenhouse.io",
       "Lever": "lever.co", "Teamtailor": "teamtailor.com", "Workable": "workable.com", "TOTVS RH": "totvs.app"}
LOCAIS_ATS = ["Porto Alegre", "Rio Grande do Sul"]
# empresas reais vistas no teste de controle de 09/12 (só viram CONSULTA "<empresa> carreiras", não entram na lista de fontes)
EMPRESAS_SEMENTE = ["Lojas Renner", "Santa Casa de Porto Alegre", "Rede La Salle", "Edenred", "Instituto Caldeira", "Intercity Hotéis",
                    "Oleoplan", "Webcontinental", "Officium", "ABF Developments"]
PADRAO_LINK_VAGA = re.compile(r"/(?:jobs?|vagas?|vacancy|vacancies|opportunit(?:y|ies)|careers?/\w+|positions?|job-?openings?)/[^/?#]{3,}", re.I)
# Os 3 buscadores devolvem quase só os grandes portais (Indeed, LinkedIn, Glassdoor, Infojobs, Vagas.com, Catho), que o robô já cobre ou não lê.
# Pedimos ao buscador para tirá-los, assim sobram anúncios de empresas, consultorias e páginas "trabalhe conosco".
EXCLUIR_SITES = " -site:linkedin.com -site:indeed.com -site:br.indeed.com -site:glassdoor.com.br -site:infojobs.com.br -site:catho.com.br -site:vagas.com.br -site:jooble.org -site:br.jooble.org -site:jobrapido.com -site:bne.com.br"
SEM_RESULTADO = re.compile(r"captcha|unusual traffic|are you a human|verifica[cç][aã]o|robot|blocked|access denied", re.I)
CANDIDATURA = re.compile(r"candidat|inscre|enviar (?:seu )?curr[ií]culo|aplicar|apply|envie (?:seu )?curr[ií]culo|cadastre.se|trabalhe conosco", re.I)
MAX_PAGINAS_URL_VISTAS = 900
REVISITA_DIAS = 14


def _sem_acento(s):
    import unicodedata
    return unicodedata.normalize("NFD", s or "").encode("ascii", "ignore").decode().lower()


def _limpa_comp(c):
    c = re.sub(r"\(.*?\)", "", c or "")
    c = c.split("/")[0]
    return re.sub(r"\s+", " ", c).strip().lower()


def _fala_buscador(t):
    """O Bing joga fora o "&": a consulta "analista fp&a" virava "analista fp" e trazia Foreign Policy e FP Canada.
    Troca por palavras que o anúncio realmente usa."""
    return re.sub(r"fp\s*&\s*a", "planejamento financeiro", t or "", flags=re.I)


TERMOS_ATS = ["financeiro", "controladoria", "planejamento financeiro", "administrativo financeiro", "contas a pagar"]


def montar_consultas(perfil, cidades=None):
    """Todas as consultas possíveis, como lista de dicts {id, q, tipo}. A escolha de quais rodar fica com escolher()."""
    cidades = cidades or CIDADES
    cargos = [_fala_buscador(c.strip().lower()) for c in (perfil.get("cargos") or []) if c.strip()]
    comps = [_fala_buscador(x) for x in (_limpa_comp(c) for c in (perfil.get("competencias") or [])) if len(x) > 3]
    out = {}
    for c in cargos:
        for l in cidades:
            for m in MODELOS_CARGO:
                q = m.format(c=c, l=l)
                out[q] = {"q": q, "tipo": "cargo"}
    for k in comps:
        for c in [_fala_buscador(x) for x in CARGOS_BASE_COMP]:
            for l in cidades[:4]:
                for m in MODELOS_COMP:
                    q = m.format(c=c, k=k, l=l)
                    out[q] = {"q": q, "tipo": "competência"}
    for nome, host in ATS.items():                      # PARTE A: termo curto × sistema de recrutamento (cargo inteiro entre aspas não achava nada)
        for t in TERMOS_ATS:
            q = f'site:{host} {t} "Porto Alegre"'
            out[q] = {"q": q, "tipo": "ats", "ats": nome}
        q = f'site:{host} financeiro "Rio Grande do Sul"'
        out[q] = {"q": q, "tipo": "ats", "ats": nome}
    for q, d in out.items():
        d["id"] = hashlib.md5(q.encode()).hexdigest()[:10]
    return list(out.values())


def consultas_empresas(est, extras=(), limite=30):
    """PARTE A: "descobrir pelo portal, ler pela empresa". Para cada empresa vista em portais que o robô não lê (ou semente), procura a
    página de carreira dela. A empresa vira CONSULTA, nunca fonte da lista: a lista só muda com a sua aprovação."""
    nomes, vistos = [], set()
    for n in list(extras) + EMPRESAS_SEMENTE + list((est.get("empresas") or {})):
        n = re.sub(r"\s+", " ", (n or "")).strip()
        k = _sem_acento(n)
        if len(n) < 3 or "confidencial" in k or k in vistos:
            continue
        vistos.add(k)
        nomes.append(n)
    out = []
    for n in nomes[:limite]:
        for q in (f'"{n}" carreiras vagas financeiro "Porto Alegre"', f'"{n}" trabalhe conosco coordenador OR analista OR gerente financeiro'):
            out.append({"q": q, "tipo": "empresa", "empresa": n, "id": hashlib.md5(q.encode()).hexdigest()[:10]})
    return out


def links_de_vagas(url, html, limite=8):
    """Página de carreira/lista de uma empresa: devolve os links de anúncios individuais do mesmo site (para abrir um a um)."""
    base = urlparse(url)
    out = []
    for m in re.finditer(r'href=["\']([^"\'#>\s]+)["\']', html or "", re.I):
        href = m.group(1)
        if href.startswith("//"):
            href = base.scheme + ":" + href
        elif href.startswith("/"):
            href = f"{base.scheme}://{base.netloc}{href}"
        elif not href.startswith("http"):
            continue
        u = urlparse(href)
        if u.netloc.lower() != base.netloc.lower() or not PADRAO_LINK_VAGA.search(u.path) or u.path.rstrip("/") == base.path.rstrip("/"):
            continue
        if re.search(r"\.(?:png|jpe?g|svg|css|js|pdf)$", u.path, re.I):
            continue
        if href not in out:
            out.append(href)
        if len(out) >= limite:
            break
    return out


def ats_do_host(host):
    h_ = (host or "").lower()
    for nome, d in ATS.items():
        if h_ == d or h_.endswith("." + d):
            return nome
    return ""


def variacoes(est, perfil, cidades=None, limite=60):
    """APRENDIZADO: novas consultas a partir do que a própria busca já achou.
    - cargo EXATO de cada vaga aceita × 3 cidades (o anúncio real costuma usar o nome dele, não o do perfil);
    - "<empresa> trabalhe conosco" de cada empresa que já anunciou (acha as outras vagas dela);
    - consultas que deram vaga, trocando só a cidade (a mesma ideia em outra cidade da região)."""
    cidades = cidades or CIDADES
    out = {}
    def add(q, tipo="variação"):
        out.setdefault(q, {"q": q, "tipo": tipo, "id": hashlib.md5(q.encode()).hexdigest()[:10]})
    for t in list((est.get("titulos") or {}))[-25:]:
        for l in cidades[:3]:
            add(f"vaga {t.lower()} {l}")
    for emp in list((est.get("empresas") or {}))[-20:]:
        add(f"{emp} trabalhe conosco vagas Rio Grande do Sul")
    for p in est.get("placar", {}).values():
        if p.get("hits", 0) > 0 and p.get("tipo") != "variação":
            for l in cidades:
                if l in p["q"]:
                    for l2 in cidades[:6]:
                        if l2 != l:
                            add(p["q"].replace(l, l2))
                    break
    return list(out.values())[:limite]


def sugerir_fontes(est, hosts_conhecidos=(), minimo_aceitas=2, minimo_listas=3):
    """Sites que a busca aberta descobriu e que MERECEM virar fonte fixa (quem decide é o André, nada entra sozinho):
    - deu 2+ vagas compatíveis em páginas diferentes; ou
    - apareceu 3+ vezes como 'página de lista de vagas' (é onde a empresa publica a lista)."""
    conhecidos = {h.replace("www.", "") for h in hosts_conhecidos}
    sug = []
    for host, d in (est.get("dominios") or {}).items():
        if any(host == k or host.endswith("." + k) for k in conhecidos):
            continue
        listas = (d.get("rej") or {}).get("parece página de lista de vagas", 0)
        if d.get("aceitas", 0) >= minimo_aceitas or listas >= minimo_listas:
            sug.append({"host": host, "aceitas": d.get("aceitas", 0), "listas": listas, "exemplo": d.get("exemplo", ""), "ult": d.get("ult", "")})
    return sorted(sug, key=lambda x: (-x["aceitas"], -x["listas"]))[:30]


def tendencia(historico):
    """Compara os últimos 7 registros com os 7 anteriores: vagas aceitas por 100 páginas abertas."""
    def taxa(bloco):
        pg = sum(b.get("paginas", 0) for b in bloco)
        return round(100.0 * sum(b.get("aceitas", 0) for b in bloco) / pg, 1) if pg else None
    ult, ant = historico[-7:], historico[-14:-7]
    a, b = taxa(ult), taxa(ant)
    return {"agora": a, "antes": b, "sobe": (a is not None and b is not None and a > b), "desce": (a is not None and b is not None and a < b)}


def escolher(consultas, placar, quantas, semente):
    """Mistura o que já deu certo (placar alto) com consultas nunca testadas e algumas ao acaso. Descarta as que só deram ruído."""
    rnd = random.Random(semente)
    boas, novas, fracas = [], [], []
    for c in consultas:
        p = placar.get(c["id"])
        if not p:
            novas.append(c)
        elif p.get("testes", 0) >= 4 and p.get("hits", 0) == 0:
            fracas.append(c)
        else:
            boas.append((p.get("hits", 0) / max(1, p.get("testes", 1)), c))
    boas.sort(key=lambda x: -x[0])
    rnd.shuffle(novas)
    rnd.shuffle(fracas)
    n_boas = min(len(boas), quantas // 3)
    n_novas = min(len(novas), quantas - n_boas - (1 if fracas else 0))
    esc = [c for _, c in boas[:n_boas]] + novas[:n_novas]
    faltam = quantas - len(esc)
    if faltam > 0:          # nada novo sobrando: revisita as boas e, por último, as fracas (a cada tanto o resultado muda)
        esc += [c for _, c in boas[n_boas:n_boas + faltam]]
        faltam = quantas - len(esc)
    if faltam > 0:
        esc += fracas[:faltam]
    return esc[:quantas]


def _titulo_pagina(html):
    m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.I | re.S)
    t = re.sub(r"<[^>]+>", " ", m.group(1)) if m else ""
    if not t.strip():
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
        t = re.sub(r"<[^>]+>", " ", m.group(1)) if m else ""
    import html as _h
    t = re.sub(r"\s+", " ", _h.unescape(t)).strip()
    return re.split(r"\s+[|–—]\s+|\s+-\s+(?=[A-ZÀ-Ú])", t)[0].strip()[:140]


def avaliar_pagina(url, html, h):
    """Decide se a página é UM anúncio compatível. Devolve (vaga|None, motivo)."""
    if not html:
        return None, "página não abriu"
    ctx = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    texto = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", ctx))
    if h["encerrada"].search(texto[:60000]):
        return None, "vaga encerrada"
    info = h["info_estruturada"](html)
    titulo = (info or {}).get("titulo") or _titulo_pagina(html)
    n = h["nivel"](titulo)
    if not n:
        return None, "título não é cargo do perfil"
    if not info and not CANDIDATURA.search(texto[:30000]):
        return None, "sem sinal de candidatura (parece lista ou artigo)"
    if not info and len(re.findall(r"(?i)\bvagas?\b", texto[:6000])) > 25:
        return None, "parece página de lista de vagas"
    v = {"titulo": titulo, "empresa": (info or {}).get("empresa", ""), "url": url, "nivel": n,
         "data_iso": (info or {}).get("data_iso"), "data": None, "verificada": True,
         "descricao": ((info or {}).get("descricao") or texto)[:1500], "plataforma": "busca_aberta"}
    if info and info.get("remoto"):
        loc, reg = "Remoto", "remoto"
    else:
        loc, reg = h["detectar_local"]((((info or {}).get("cidade") or "") + " " + ((info or {}).get("uf") or "") + " " + texto[:3500]), titulo)
        if reg == "?" and info and info.get("uf", "").upper() in ("RS", "RIO GRANDE DO SUL"):
            loc, reg = (info.get("cidade") or "RS"), "rs"
    if reg not in ("poa", "rs", "remoto"):
        return None, "fora do RS ou local não informado"
    v["local"], v["regiao"] = loc, reg
    if v["data_iso"]:
        d = v["data_iso"]
        v["data"] = d[8:10] + "/" + d[5:7] + "/" + d[:4]
    return v, "ok"


PALAVRAS_AREA = re.compile(r"financ|contab|controlad|fiscal|tribut|administrativ|faturament|cobran[cç]a|tesour|fp&a|credito|crédito|auditor|compras|contas a (?:pagar|receber)|backoffice|back office", re.I)


def teste_de_rigor(url, titulo, html, motivo, h):
    """MADRUGADA: reavalia uma página que o rigor normal RECUSOU, com regra mais frouxa, para medir quantas vagas boas podemos estar perdendo.
    Só mede e sugere: nenhuma regra muda sozinha. Devolve a regra frouxa que a salvaria (ou None)."""
    texto = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"<script.*?</script>|<style.*?</style>", " ", html or "", flags=re.S | re.I)))
    if h["encerrada"].search(texto[:60000]):
        return None
    if motivo == "título não é cargo do perfil":
        # área certa, mas o nome do cargo não está no perfil -> candidato a cargo novo no perfil
        if PALAVRAS_AREA.search(titulo or "") and CANDIDATURA.search(texto[:30000]):
            return "cargo_fora_do_perfil"
    elif motivo == "sem sinal de candidatura (parece lista ou artigo)":
        return "sem_botao_de_candidatura"       # título é cargo do perfil; faltou só o texto/botão de candidatura
    elif motivo == "fora do RS ou local não informado":
        loc, reg = h["detectar_local"](texto[:3500], titulo)
        if reg == "?":
            return "local_nao_informado"        # nem disse que é fora do RS: pode ser vaga da região sem cidade no texto
    return None


SUGESTAO_REGRA = {
    "cargo_fora_do_perfil": "Há anúncios da sua área com nomes de cargo que o perfil não tem. Veja os exemplos e, se fizer sentido, acrescente esses cargos ao perfil.",
    "sem_botao_de_candidatura": "Páginas com cargo do perfil foram recusadas só por não ter botão/texto de candidatura. Pode valer afrouxar essa exigência.",
    "local_nao_informado": "Páginas com cargo do perfil não dizem a cidade. Pode valer aceitá-las como 'local a confirmar'.",
}


def carregar_estado(p):
    try:
        e = json.loads(Path(p).read_text("utf-8"))
    except Exception:  # noqa
        e = {}
    e.setdefault("placar", {})
    e.setdefault("motores", {})
    e.setdefault("urls", {})
    e.setdefault("historico", [])
    e.setdefault("dominios", {})     # por site: quantas páginas abriu, aceitou e por que recusou (base das sugestões de fonte)
    e.setdefault("titulos", {})      # cargos EXATOS dos anúncios aceitos (viram consultas novas)
    e.setdefault("rigor", {})        # teste de rigor: páginas recusadas que uma regra mais frouxa teria aceitado
    e.setdefault("empresas", {})     # empresas que já anunciaram (viram "trabalhe conosco")
    e.setdefault("ats", {})          # por sistema de recrutamento: consultas, páginas abertas, vagas aceitas
    return e


def buscar(h, perfil, estado_path, profundo=False, hoje="", pausa=1.6, max_vagas=20):
    """h: nivel, detectar_local, resultados_busca(motor, q)->(ok, urls), abrir(url)->(status, html, url_final), info_estruturada,
    encerrada (regex), hosts_nao (tuple), spam (lista de domínios).
    Devolve (lidas, vagas, erro, info, resumo) como o módulo de agregadores."""
    est = carregar_estado(estado_path)
    consultas = montar_consultas(perfil)
    consultas += [c for c in variacoes(est, perfil) if c["id"] not in {x["id"] for x in consultas}]
    consultas += [c for c in consultas_empresas(est, h.get("empresas_portais") or []) if c["id"] not in {x["id"] for x in consultas}]
    if not consultas:
        return 0, [], "o perfil.json está sem cargos: gere o perfil no painel", "", {}
    quantas = 36 if profundo else 8
    max_pag = 90 if profundo else 28
    # PARTE A: metade da rodada vai para sistemas de recrutamento e páginas de empresas; o resto segue como antes
    especiais = [c for c in consultas if c["tipo"] in ("ats", "empresa")]
    comuns = [c for c in consultas if c["tipo"] not in ("ats", "empresa")]
    n_esp = min(len(especiais), max(3, quantas // 2))
    esc = escolher(especiais, est["placar"], n_esp, semente=f"{hoje}-{int(profundo)}-a") + escolher(comuns, est["placar"], quantas - n_esp, semente=f"{hoje}-{int(profundo)}")
    # ordem dos buscadores: o que mais respondeu até hoje vai primeiro; o que nunca respondeu só é tentado de vez em quando
    def _taxa(m):
        ms = est["motores"].get(m, {"ok": 0, "bloq": 0})
        return (ms["ok"] + 1) / (ms["ok"] + ms["bloq"] + 2)
    ordem = sorted(MOTORES, key=lambda m: -_taxa(m))
    def _pular(m, i):
        ms = est["motores"].get(m, {"ok": 0, "bloq": 0})
        return (not profundo) and ms["ok"] == 0 and ms["bloq"] >= 12 and i % 5 != 0     # sempre bloqueado: 1 tentativa a cada 5 consultas
    resumo = {"ignoradas_portais": 0, "consultas": 0, "respondeu": 0, "bloqueado": 0, "urls": 0, "paginas": 0, "aceitas": 0, "rejeitadas": {}, "motores": {}, "amostra": []}
    candidatos = {}     # url -> (consulta, motor)
    for i_c, c in enumerate(esc):
        resumo["consultas"] += 1
        hits_motor = None
        for motor in ordem:
            if _pular(motor, i_c):
                continue
            ms = est["motores"].setdefault(motor, {"ok": 0, "bloq": 0})
            ok, urls = h["resultados_busca"](motor, c["q"] + EXCLUIR_SITES)
            time.sleep(pausa)
            if not ok:
                ms["bloq"] += 1
                resumo["bloqueado"] += 1
                resumo["motores"].setdefault(motor, {"ok": 0, "bloq": 0})["bloq"] += 1
                continue
            ms["ok"] += 1
            resumo["respondeu"] += 1
            resumo["motores"].setdefault(motor, {"ok": 0, "bloq": 0})["ok"] += 1
            for u in urls:
                candidatos.setdefault(u.split("#")[0], (c, motor))
            hits_motor = motor
            if not profundo:     # dia normal: um buscador que respondeu basta
                break
        p = est["placar"].setdefault(c["id"], {"q": c["q"], "tipo": c["tipo"], "testes": 0, "hits": 0, "urls": 0})
        p["testes"] += 1
    vagas, rej_motivo = {}, resumo["rejeitadas"]
    hn = tuple(h["hosts_nao"])
    spam = set(h.get("spam") or [])
    corte = hoje
    urls_vistas = est["urls"]
    fila = list(candidatos.items())
    abertas_lista = 0
    i_f = 0
    while i_f < len(fila):
        u, (c, motor) = fila[i_f]
        i_f += 1
        host = urlparse(u).netloc.lower().replace("www.", "")
        if not u.startswith("http") or any(x in host for x in hn) or any(host == s or host.endswith("." + s) for s in spam):
            resumo["ignoradas_portais"] += 1
            continue
        resumo["urls"] += 1
        anterior = urls_vistas.get(u)
        if anterior and anterior.get("r") != "ok" and hoje and anterior.get("d", "") >= _dias_atras(hoje, REVISITA_DIAS):
            continue        # já avaliada e recusada há pouco: não gasta tentativa de novo
        if resumo["paginas"] >= max_pag:
            break
        resumo["paginas"] += 1
        st, html, final = h["abrir"](u)
        v, motivo = avaliar_pagina(final or u, html if st == 200 else "", h) if st == 200 else (None, f"HTTP {st}")
        a_nome = ats_do_host(host)
        if a_nome:
            sa = est["ats"].setdefault(a_nome, {"paginas": 0, "aceitas": 0, "listas": 0, "ult": ""})
            sa["paginas"] += 1
            sa["ult"] = hoje
        if not v and st == 200 and html and (motivo in ("parece página de lista de vagas", "sem sinal de candidatura (parece lista ou artigo)") or (motivo == "título não é cargo do perfil" and not PADRAO_LINK_VAGA.search(urlparse(u).path))) and abertas_lista < 12:
            novos = [x for x in links_de_vagas(final or u, html) if x not in candidatos and x not in urls_vistas]
            if novos:                       # página de carreira de empresa: abre os anúncios individuais dela
                abertas_lista += 1
                if a_nome:
                    est["ats"][a_nome]["listas"] += 1
                resumo["listas_abertas"] = resumo.get("listas_abertas", 0) + 1
                for x in novos:
                    candidatos[x] = (c, motor)
                    fila.append((x, (c, motor)))
        placar = est["placar"].get(c["id"])
        if placar is not None:
            placar["urls"] += 1
        urls_vistas[u] = {"d": hoje, "r": "ok" if v else motivo}
        dm = est["dominios"].setdefault(host, {"vistas": 0, "aceitas": 0, "rej": {}, "exemplo": "", "ult": ""})
        dm["vistas"] += 1
        dm["ult"] = hoje
        if v:
            dm["aceitas"] += 1
            if a_nome:
                est["ats"][a_nome]["aceitas"] += 1
                resumo.setdefault("ats", {})[a_nome] = resumo.get("ats", {}).get(a_nome, 0) + 1
            dm["exemplo"] = v["url"][:140]
            if v.get("titulo"):
                est["titulos"][v["titulo"][:80]] = hoje
            if v.get("empresa"):
                est["empresas"][v["empresa"][:60]] = hoje
        else:
            dm["rej"][motivo] = dm["rej"].get(motivo, 0) + 1
            if motivo == "parece página de lista de vagas" and not dm["exemplo"]:
                dm["exemplo"] = u[:140]
        if v:
            v["via"] = {"ddg": "DuckDuckGo", "bing": "Bing", "google": "Google"}.get(motor, motor)
            v["consulta"] = c["q"]
            if v["url"] not in vagas:
                vagas[v["url"]] = v
                resumo["aceitas"] += 1
                if placar is not None:
                    placar["hits"] += 1
        else:
            if st == 200 and html:
                try:
                    fr = teste_de_rigor(u, _titulo_pagina(html), html, motivo, h)
                except Exception:  # noqa
                    fr = None
                if fr:
                    rg = est["rigor"].setdefault(fr, {"n": 0, "amostra": []})
                    rg["n"] += 1
                    resumo.setdefault("rigor", {}).setdefault(fr, 0)
                    resumo["rigor"][fr] += 1
                    if len(rg["amostra"]) < 10 and not any(a["url"] == u[:140] for a in rg["amostra"]):
                        rg["amostra"].append({"url": u[:140], "titulo": _titulo_pagina(html)[:90], "d": hoje})
            rej_motivo[motivo] = rej_motivo.get(motivo, 0) + 1
            if len(resumo["amostra"]) < 14 and st == 200:
                resumo["amostra"].append({"url": u[:140], "titulo": _titulo_pagina(html)[:90], "motivo": motivo})
        time.sleep(0.3)
    if len(urls_vistas) > MAX_PAGINAS_URL_VISTAS:
        for k in sorted(urls_vistas, key=lambda k: urls_vistas[k].get("d", ""))[:len(urls_vistas) - MAX_PAGINAS_URL_VISTAS]:
            urls_vistas.pop(k, None)
    for k in ("titulos", "empresas"):                     # guarda só os 40 mais recentes
        if len(est[k]) > 40:
            for x in sorted(est[k], key=lambda y: est[k][y])[:len(est[k]) - 40]:
                est[k].pop(x, None)
    if len(est["dominios"]) > 400:
        for x in sorted(est["dominios"], key=lambda y: (est["dominios"][y]["aceitas"], est["dominios"][y]["ult"]))[:len(est["dominios"]) - 400]:
            est["dominios"].pop(x, None)
    lista = sorted(vagas.values(), key=lambda v: (v["nivel"] != "Alta", -int((v.get("data_iso") or "0000-00-00").replace("-", ""))))[:max_vagas]
    est["historico"] = (est["historico"] + [{"d": hoje, "profundo": profundo, **{k: resumo[k] for k in ("consultas", "respondeu", "bloqueado", "urls", "paginas", "aceitas")}}])[-30:]
    est["sugestoes_regra"] = [{"regra": k, "n": v["n"], "texto": SUGESTAO_REGRA[k]} for k, v in est["rigor"].items() if v["n"] >= 5 and k in SUGESTAO_REGRA]
    est["sugestoes_fonte"] = sugerir_fontes(est, h.get("hosts_conhecidos") or ())
    est["tendencia"] = tendencia(est["historico"])
    est["ultimo"] = {"d": hoje, "resumo": {k: v for k, v in resumo.items() if k != "estado"}}
    resumo["estado"] = est         # o robô junta os lotes e grava no repositório (cada lote roda em máquina separada)
    try:
        Path(estado_path).parent.mkdir(exist_ok=True)
        Path(estado_path).write_text(json.dumps(est, ensure_ascii=False, indent=1), "utf-8")
    except Exception:  # noqa
        pass
    erro = None
    if resumo["consultas"] and not resumo["respondeu"]:
        erro = "os 3 buscadores bloquearam o robô nesta rodada (nenhuma consulta respondeu)"
    info = (f"{resumo['consultas']} consultas · buscadores responderam {resumo['respondeu']}× e bloquearam {resumo['bloqueado']}× · "
            f"{resumo['ignoradas_portais']} resultados de portais ignorados · {resumo['paginas']} páginas abertas · {resumo['aceitas']} vaga(s) compatível(is)")
    return resumo["paginas"], lista, erro, info, resumo


def _dias_atras(hoje, n):
    import datetime
    try:
        return (datetime.date.fromisoformat(hoje) - datetime.timedelta(days=n)).isoformat()
    except Exception:  # noqa
        return ""
