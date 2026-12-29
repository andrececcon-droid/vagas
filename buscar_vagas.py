#!/usr/bin/env python3
"""Busca diária de vagas: testa cada fonte de fontes.json e gera docs/index.html."""
import html as html_mod
import base64, json, os, random, re, socket, sys, time, unicodedata, datetime as dt
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse
import requests
from bs4 import BeautifulSoup
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

RAIZ = Path(__file__).parent
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
BRT = dt.timezone(dt.timedelta(hours=-3))
# Cargos que o André procura (edite à vontade). ALTA = cargo-alvo; MEDIA = cargo parecido.
ALTA = ["gerente administrativo financeiro", "gerente administrativo e financeiro", "gerente financeiro",
        "gerente de controladoria", "controller", "controladoria", "coordenador financeiro",
        "coordenador administrativo", "gestor financeiro", "gestor administrativo", "fp&a",
        "planejamento financeiro", "analista financeiro", "analista de planejamento", "tesouraria",
        "administrativo financeiro", "administrativo e financeiro", "financeiro e administrativo",
        "gerente de finanças", "gerente de financas", "coordenador de finanças", "coordenador de financas",
        "head de finanças", "head de financas", "analista de finanças", "analista de financas",
        "superintendente financeiro", "superintendente administrativo",
        "diretor financeiro", "diretora financeira", "diretor de finanças", "diretor de financas",
        "diretor administrativo financeiro", "diretor administrativo e financeiro",
        "head financeiro", "head de finanças", "chief financial officer"]
CFO_RE = re.compile(r"\bcfo\b", re.I)   # sigla CFO só como palavra inteira (não confundir com CFOP)
MEDIA = ["financeiro", "financeira", "administrativo", "contas a pagar", "contas a receber", "contábil",
         "contabil", "orçamento", "faturamento", "custos", "cobrança", "cobranca", "tesoureiro", "business partner financeiro", "finanças", "financas"]
SAL_MIN = 7000        # Grande POA / remoto: salário informado abaixo disso é descartado
SAL_INTERIOR = 12000  # interior do RS só vale com salário acima disso (se informado)
NOTA_MIN = 65   # vaga com nota menor que isso não aparece no painel (fica na Auditoria, com o motivo)
# Cargos fora do nível dele (palavras inteiras)
EXCLUIR = ["estágio", "estagiário", "estagiario", "aprendiz", "trainee", "júnior", "junior", "jr", "jr.",
           "assistente", "auxiliar", "vendedor", "motorista", "segurança", "vigilante", "limpeza", "operador"]
EXCL_RE = re.compile(r"\b(?:" + "|".join(re.escape(x) for x in EXCLUIR) + r")(?!\w)")

# Competências do currículo: procuradas na descrição de cada vaga
COMPETENCIAS = {
    "Fluxo de caixa": r"fluxo de caixa",
    "Conciliação": r"concilia",
    "Contas a pagar e receber": r"contas a (?:pagar|receber)",
    "Orçamento / forecast": r"orçament|budget|forecast",
    "FP&A / planejamento financeiro": r"fp&a|planejamento financeiro|planejamento estratégico",
    "Relatórios gerenciais e indicadores": r"relat[óo]rios gerenciais|informações gerenciais|\bdre\b|indicadores|\bkpis?\b",
    "Custos e margem": r"custos|margem|rentabilidade|precifica",
    "Faturamento e cobrança": r"faturamento|cobran[çc]a|notas fiscais",
    "Contratos e convênios": r"contratos|conv[êe]nios|licita",
    "ERP (Omie, Conta Azul, SAP...)": r"\berp\b|\bsap\b|omie|conta azul|totvs|protheus|bling|linx",
    "Liderança de equipes": r"lideran[çc]a|gest[ãa]o de equipes?|liderar|coordenar equipes?",
    "Fechamento contábil": r"fechamento (?:cont[áa]bil|mensal)|balancete",
    "Excel / BI / dados": r"\bexcel\b|power ?bi|business intelligence|an[áa]lise de dados|\bsql\b|python",
    "Compliance fiscal e trabalhista": r"compliance|obriga[çc][õo]es (?:fiscais|acess[óo]rias)|trabalhista",
    "Tesouraria e crédito": r"tesouraria|capta[çc][ãa]o|negocia[çc][õo]es banc[áa]rias|cr[ée]dito",
    "Fornecedores e compras": r"fornecedores|compras|suprimentos",
    "Gestão de pessoas (folha, admissões)": r"folha de pagamento|admiss[õo]es|demiss[õo]es|departamento pessoal",
    "Impostos e tributação": r"tribut|impostos|icms|pis/?cofins|irpj|csll|\bsped\b",
    "Consolidação / IFRS / BR GAAP": r"consolida[çc][ãa]o|\bifrs\b|br gaap|cpc",
    "Auditoria e controles internos": r"auditoria|controles internos|sox|riscos",
    "BI e dashboards": r"power ?bi|dashboards?|tableau|qlik",
    "Inglês": r"ingl[êe]s|english",
}
COMP_RE = {k: re.compile(v, re.I) for k, v in COMPETENCIAS.items()}
PERFIL = {"cargos": [], "competencias": [], "gerado": ""}   # vem de perfil.json (gerado pelo painel a partir do currículo)


def carregar_perfil():
    """Lê perfil.json (sem dados pessoais): cargos e competências do currículo. Os cargos entram na busca."""
    global PERFIL
    f = RAIZ / "perfil.json"
    if not f.exists():
        return
    try:
        d = json.loads(f.read_text("utf-8"))
        cargos = [sem_acento_min(c) for c in d.get("cargos", []) if isinstance(c, str) and 4 <= len(c) <= 60]
        PERFIL = {"cargos": cargos, "competencias": [c for c in d.get("competencias", []) if c in COMPETENCIAS],
                  "gerado": d.get("gerado", "")}
        for c in cargos:
            if c not in ALTA and CARGO_RE.search(c) and not EXCL_RE.search(c) and not CONTABIL_RE.search(c):
                ALTA.append(c)
    except Exception as e:  # noqa
        print("perfil.json inválido:", str(e)[:80])


def sem_acento_min(s):
    return " ".join(str(s).lower().split())

# Um título só vale como vaga se tiver nome de cargo e não for link de menu ("Solicite um orçamento"...)
# Vagas de contabilidade pura (contador, analista contábil...) ficam fora
CONTABIL_RE = re.compile(r"\b(?:contador(?:a)?|contabilista|contabilidade|cont[áa]bil|cont[áa]beis|tribut[áa]ri[oa]s?|tributarista|fiscal|fiscais|escritur[aá]ri[oa]|"
                         r"(?:analista|coordenador|coordenadora|gerente|supervisor|supervisora|especialista|"
                         r"consultor|consultora|auditor|auditora|tributarista)\s+(?:de\s+|em\s+)?(?:cont[áa]bil|contabilidade)|"
                         r"cont[áa]bil\s*(?:pleno|s[êe]nior|pl|sr)\b|cont[áa]bil\s*/\s*fiscal)", re.I)
# Exigência de ser contador (registro no CRC) na descrição
CRC_RE = re.compile(r"\bCRC\b|conselho regional de contabilidade", re.I)
# Texto do cartão que vem junto com o título em alguns sites ("... Empresa confidencial Presencial CLT ...")
CORTE_TITULO = re.compile(r"\s+(?:Empresa confidencial|Vaga confidencial|Presencial|H[ií]brido|Home ?office|CLT\b|PJ\b|"
                          r"\d+ vagas?|Publicada|Ver vaga|A combinar|R\$ ?\d)", re.I)


def limpar_titulo(t):
    m = CORTE_TITULO.search(t)
    t = t[:m.start()] if m else t
    t = re.sub(r"^NOVA\s+BM VAGAS\s+Unidade\s+\w+\s+", "", t, flags=re.I)
    t = re.sub(r"\s*\((?:c[óo]d(?:igo)?\.?:?|ref\.?:?|vaga)\s*:?\s*\w+\)\s*$", "", t, flags=re.I)   # "(cód.: 1600)" no fim
    ach = achar_local_uf(t)
    if ach and ach[0] >= 8:
        t = t[:ach[0]]                       # a cidade que vem dentro do título não faz parte do cargo
    return t.strip(" →-–|:·")

CARGO_RE = re.compile(r"\b(?:analista|assistente|auxiliar|gerente|coordenador|coordenadora|supervisor|supervisora|"
                      r"gestor|gestora|diretor|diretora|controller|controlador|controladora|especialista|consultor|"
                      r"consultora|contador|contadora|tesoureiro|tesoureira|executivo|executiva|l[ií]der|head|"
                      r"cfo|chief financial officer|business partner|encarregado|encarregada|t[ée]cnico|t[ée]cnica|comprador|compradora|"
                      r"planejador|planejadora|auditor|auditora|or[çc]amentista|faturista|analyst|manager|superintendente)\b", re.I)
NAO_VAGA = re.compile(r"solicit|pe[çc]a um|fa[çc]a (?:seu|um)|fale conosco|seja (?:um )?(?:nosso )?fornecedor|"
                      r"cadastro de fornecedor|[áa]rea do fornecedor|anuncie|cota[çc][ãa]o|portal d[oa]|acesse|segunda via|"
                      r"boleto|mensalidade|[áa]rea d[oa] (?:aluno|cliente)|ouvidoria|transpar[êe]ncia|informa[çc][õo]es", re.I)
DATA_RE = re.compile(r"publicada em \d{1,2} de [a-zç]+\.?|\d{2}/\d{2}/\d{4}|há \d+ (?:minutos?|horas?|dias?|semanas?|mês|meses)|hoje|ontem", re.I)

# Local da vaga
UF_FORA = "AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RO|RR|SC|SP|SE|TO"
ESTADOS_FORA = ["minas gerais", "são paulo", "rio de janeiro", "santa catarina", "paraná", "bahia",
                "pernambuco", "ceará", "goiás", "distrito federal", "espírito santo", "mato grosso"]
GRANDE_POA = ["porto alegre", "canoas", "são leopoldo", "novo hamburgo", "gravataí", "cachoeirinha",
              "alvorada", "viamão", "esteio", "sapucaia do sul", "guaíba", "eldorado do sul",
              "campo bom", "sapiranga", "estância velha", "ivoti", "dois irmãos", "nova santa rita",
              "charqueadas", "taquara", "parobé", "glorinha", "araricá", "arroio dos ratos", "barão do triunfo",
              "butiá", "capela de santana", "igrejinha", "montenegro", "nova hartz", "portão", "rolante",
              "santo antônio da patrulha", "são jerônimo", "são sebastião do caí", "triunfo"]
_W = r"[A-ZÁÉÍÓÚÂÊÔÃÕÇ][\wáéíóúâêôãõç']+"
_CID = rf"((?:{_W}\s+(?:(?:do|de|da|dos|das)\s+)?){{0,2}}{_W})"
CIDADE_UF = re.compile(_CID + rf"\s*[-–/,]\s*({UF_FORA})\b")
CIDADE_RS = re.compile(_CID + r"\s*[-–/,]\s*RS\b")


NAO_CIDADE = {"pagar", "receber", "financeiro", "financeira", "administrativo", "administrativa", "analista", "gerente",
              "coordenador", "pleno", "senior", "sênior", "junior", "júnior", "contas", "compras", "fiscal", "custos",
              "controller", "vendas", "comercial", "faturamento", "cobrança", "cobranca", "tesouraria", "rh", "ti"}


def achar_local_uf(t):
    """Procura 'Cidade / UF' no texto. Devolve (início da cidade, 'Cidade - UF', 'fora' ou 'rs') ou None."""
    for rx, regiao in ((CIDADE_UF, "fora"), (CIDADE_RS, "rs")):
        for m in rx.finditer(t):
            palavras = m.group(1).split()
            while len(palavras) >= 3 and palavras[0].isupper() and not palavras[1].isupper():
                palavras.pop(0)                          # "RECEBER Belo Horizonte" -> "Belo Horizonte"
            while palavras and palavras[0].lower() in NAO_CIDADE:
                palavras.pop(0)                          # "Financeiro Caxias do Sul" -> "Caxias do Sul"
            if not palavras:
                continue                                 # "Contas a Pagar - AP": sigla do cargo, não é estado
            cidade = " ".join(palavras)
            uf = m.group(2) if regiao == "fora" else "RS"
            try:
                inicio = t.index(cidade, m.start(1))
            except ValueError:
                inicio = m.start(1)
            return inicio, f"{cidade} - {uf}", regiao
    return None


def detectar_local(ctx, titulo=""):
    """Devolve (texto do local, região): poa, rs, remoto, fora ou ? (não informado)."""
    txt = ctx.replace(titulo, " ") if titulo else ctx
    low = txt.lower()
    for c in GRANDE_POA:
        if re.search(r"\b" + re.escape(c) + r"\b", low):
            return c.title().replace(" Do ", " do "), "poa"
    ach = achar_local_uf(txt)
    if ach and ach[2] == "fora":
        return ach[1], "fora"
    for e in ESTADOS_FORA:
        if e in low:
            return e.title(), "fora"
    if ach and ach[2] == "rs":
        return ach[1], "rs"
    if re.search(r"remot|home.?office", (txt + " " + titulo).lower()):
        return "Remoto", "remoto"
    return "", "?"


FORA_AREA_RE = re.compile(r"planejamento\s+(?:de\s+|em\s+)?(?:marketing|produ[çc][ãa]o|vendas|comercial|log[ií]stica|demanda|m[ií]dia|campanhas?|pcp|obras?|opera[çc][õo]es)|"
                          r"(?:controladoria|controller)\s+jur[ií]dic[ao]|jur[ií]dic[ao]\s+(?:controller|controladoria)|"
                          r"\brestaurante\b|\b(?:de|da|na|em)\s+lojas?\b|\blojas?\s*[-–/]|\bmotorista\b", re.I)      # outra área: planejamento de marketing/produção, jurídico, restaurante/loja


EN_EXCL_RE = re.compile(r"\b(?:junior|jr\.?|intern|internship|trainee|assistant|apprentice|clerk)\b")
EN_PT = [(r"(?:financial|finance)\s+analyst", "analista financeiro"), (r"(?:financial|finance)\s+(?:manager)|head of finance|manager of finance", "gerente financeiro"),
         (r"(?:financial|finance)\s+coordinator", "coordenador financeiro"), (r"(?:financial|finance)\s+supervisor", "supervisor financeiro"),
         (r"(?:financial|finance)\s+specialist", "especialista financeiro"), (r"treasury\s+analyst", "analista de tesouraria"),
         (r"treasury\s+manager", "gerente de tesouraria"), (r"accounts\s+payable\s+manager", "gerente de contas a pagar"),
         (r"administrative\s+manager", "gerente administrativo"), (r"administrative\s+coordinator", "coordenador administrativo"),
         (r"financial\s+planning\s+analyst", "analista de planejamento financeiro"), (r"cost\s+analyst", "analista de custos")]


def titulo_pt(t):
    """Título em inglês (Financial Analyst, Finance Manager…) vira o equivalente em português para as mesmas regras de cargo; júnior/estágio/assistente em inglês saem."""
    if EN_EXCL_RE.search(t):
        return None
    for rx, pt in EN_PT:
        t = re.sub(rx, pt, t)
    return t


def nivel(titulo):
    t = titulo.lower()
    t = re.sub(r"\([^)]*\)", " ", t)
    t = titulo_pt(t)
    if t is None or FORA_AREA_RE.search(t):
        return None   # "(STV Segurança)": o nome da empresa entre parênteses não vale como cargo
    if EXCL_RE.search(t) or CONTABIL_RE.search(t) or NAO_VAGA.search(t) or not CARGO_RE.search(t):
        return None
    if any(x in t for x in ALTA) or CFO_RE.search(t):
        return "Alta"
    if any(x in t for x in MEDIA):
        return "Média"
    return None


# Sites feitos em JavaScript costumam carregar a lista por uma chamada interna (JSON) e desenhar cartões sem <a>.
# O navegador do robô guarda esses JSONs e transforma cada vaga achada em um link, para o resto do robô tratar igual.
JSON_TITULO = ("title", "titulo", "título", "jobTitle", "job_title", "jobName", "vacancyTitle", "vacancy_title", "cargo",
               "position", "role", "name", "nome", "occupation")
JSON_LINK = ("url", "link", "href", "jobUrl", "job_url", "applyUrl", "apply_url", "publicUrl", "public_url", "vacancyUrl",
             "detailUrl", "detail_url", "permalink", "canonical", "shareUrl")
JSON_ID = ("id", "jobId", "job_id", "codigo", "código", "code", "slug", "vacancyId", "uuid")
JSON_LOCAL = ("city", "cidade", "location", "local", "localizacao", "localização", "state", "estado", "uf", "region")


def _txt_local(d):
    partes = []
    for k in JSON_LOCAL:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            partes.append(v.strip())
        elif isinstance(v, dict):
            partes += [str(x).strip() for x in v.values() if isinstance(x, str) and 1 < len(x.strip()) < 40][:3]
    return " / ".join(dict.fromkeys(partes))[:80]


def vagas_do_json(obj, saida, nivel_=0):
    """Percorre um JSON e junta {titulo, link, id, local} de tudo que parece uma vaga (título com palavra de cargo)."""
    if nivel_ > 7 or len(saida) >= 400:
        return
    if isinstance(obj, list):
        for x in obj[:600]:
            vagas_do_json(x, saida, nivel_ + 1)
    elif isinstance(obj, dict):
        titulo = next((str(obj[k]).strip() for k in JSON_TITULO if isinstance(obj.get(k), str) and 8 <= len(obj[k].strip()) <= 140
                       and CARGO_RE.search(obj[k].lower())), None)
        if titulo:
            link = next((obj[k].strip() for k in JSON_LINK if isinstance(obj.get(k), str) and obj[k].strip()[:1] in ("h", "/")), "")
            ident = next((str(obj[k]) for k in JSON_ID if obj.get(k) not in (None, "") and not isinstance(obj[k], (dict, list))), "")
            saida.append({"titulo": titulo, "link": link, "id": ident, "local": _txt_local(obj)})
        for v in obj.values():
            if isinstance(v, (list, dict)):
                vagas_do_json(v, saida, nivel_ + 1)


def html_das_vagas_da_rede(jsons, pagina):
    """Bloco HTML (um link por vaga) para somar ao HTML da página. Sem link direto, o link aponta para a própria lista."""
    achadas, vistos = [], set()
    for j in jsons:
        tmp = []
        vagas_do_json(j, tmp)
        for v in tmp:
            k = (v["titulo"].lower(), v["id"] or v["link"])
            if k not in vistos:
                vistos.add(k)
                achadas.append(v)
    if not achadas:
        return ""
    base = pagina.split("#")[0]
    linhas = []
    for i, v in enumerate(achadas[:300]):
        href = urljoin(pagina, v["link"]) if v["link"] else f"{base}#vaga-{v['id'] or i}"
        linhas.append(f'<div class="vaga-rede"><a href="{html_mod.escape(href, quote=True)}">{html_mod.escape(v["titulo"])}</a> '
                      f'<span>{html_mod.escape(v["local"])}</span></div>')
    return '<div id="vagas-via-rede">' + "".join(linhas) + "</div>"


# ---------------------------------------------------------------------------
# RECEITAS APRENDIDAS: quando o navegador do robô vê uma chamada de rede (XHR/fetch) que devolve uma lista de vagas,
# guarda método, endereço e corpo em dados/receitas.json. Nas rodadas seguintes a chamada é repetida direto, sem
# navegador, e a lista entra como se fosse a página. Vale para qualquer site, de qualquer plataforma.
# ---------------------------------------------------------------------------
RECEITAS = {}          # host -> lista de receitas (carregada de dados/receitas.json)
RECEITAS_NOVAS = []    # receitas vistas nesta rodada (vão no parcial do lote)
RUIDO_REDE = re.compile(r"google|facebook|doubleclick|analytics|cookielaw|cloudflare|hotjar|clarity\.ms|sentry|goadopt|onetrust|gtm", re.I)


def guardar_receita(pagina, metodo, rurl, corpo, n):
    if RUIDO_REDE.search(rurl):
        return
    r = {"host": urlparse(pagina).netloc, "pagina": pagina.split("#")[0], "metodo": metodo, "url": rurl, "corpo": corpo or "", "vagas": n,
         "visto_em": dt.datetime.now(BRT).strftime("%Y-%m-%d")}
    if not any(x["url"] == r["url"] and x["corpo"] == r["corpo"] for x in RECEITAS_NOVAS):
        RECEITAS_NOVAS.append(r)


def repetir_receitas(url):
    """Repete as receitas aprendidas para o host da página, só com requests. Devolve (html com as vagas, quantas receitas funcionaram)."""
    host, jsons, ok = urlparse(url).netloc, [], 0
    for rc in RECEITAS.get(host, [])[:4]:
        try:
            hd = {"User-Agent": UA, "Accept": "application/json", "Referer": rc.get("pagina") or url,
                  "Origin": f"{urlparse(url).scheme}://{host}"}
            if rc.get("metodo", "GET").upper() == "POST":
                if (rc.get("corpo") or "").strip()[:1] in ("{", "["):
                    hd["Content-Type"] = "application/json"
                rr = requests.post(rc["url"], data=(rc.get("corpo") or "").encode("utf-8"), headers=hd, timeout=25)
            else:
                rr = requests.get(rc["url"], headers=hd, timeout=25)
            if rr.status_code >= 400:
                continue
            j = rr.json()
            tmp = []
            vagas_do_json(j, tmp)
            if tmp:
                jsons.append(j)
                ok += 1
        except Exception:  # noqa
            continue
    return (html_das_vagas_da_rede(jsons, url) if jsons else ""), ok


def baixar(url, browser):
    t0 = time.time()
    if browser:
        pg = browser.new_page(user_agent=UA)
        jsons = []

        def _resp(resp):
            try:
                if len(jsons) < 20 and "json" in (resp.headers.get("content-type") or "").lower() \
                        and resp.request.resource_type in ("xhr", "fetch"):
                    corpo = resp.body()
                    if 20 < len(corpo) < 3_000_000:
                        jj = json.loads(corpo.decode("utf-8", "replace"))
                        jsons.append(jj)
                        tmp_ = []
                        vagas_do_json(jj, tmp_)
                        if len(tmp_) >= 3:        # esta chamada de rede devolve uma lista de vagas: guarda a “receita” para repetir sem navegador
                            rq = resp.request
                            guardar_receita(url, rq.method, rq.url, rq.post_data, len(tmp_))
            except Exception:  # noqa
                pass
        pg.on("response", _resp)
        try:
            r = pg.goto(url, wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(3000)
            altura = 0
            for _ in range(4):                       # rola a página: muitos sites só carregam a lista ao rolar
                nova = pg.evaluate("window.scrollTo(0, document.body.scrollHeight); document.body.scrollHeight")
                pg.wait_for_timeout(900)
                if nova == altura:
                    break
                altura = nova
            pg.wait_for_timeout(600)
            return (r.status if r else 0), pg.content() + html_das_vagas_da_rede(jsons, url), int((time.time() - t0) * 1000)
        finally:
            pg.close()
    r = requests.get(url, headers={"User-Agent": UA}, timeout=30)
    if "charset" not in r.headers.get("content-type", "").lower():
        r.encoding = "utf-8"
    return r.status_code, r.text, int((time.time() - t0) * 1000)


def contexto(a, txt):
    """Texto ao redor da vaga: sobe na página enquanto o bloco tiver só esta vaga."""
    node, melhor = a.parent, txt
    for _ in range(4):
        if node is None:
            break
        cands = sum(1 for x in node.find_all("a", href=True)
                    if nivel(limpar_titulo(" ".join(x.get_text(" ", strip=True).split()))))
        t = node.get_text(" ", strip=True)
        if cands > 1 or len(t) > 300:
            break
        melhor = t
        node = node.parent
    return melhor


LINK_VAGAS = re.compile(r"\b(vagas?|oportunidades|trabalhe conosco|carreiras?|empregos?)\b", re.I)
LINK_VAGAS2 = re.compile(r"\b(?:vagas?|oportunidades|trabalhe conosco)\b", re.I)
LINK_NAO = re.compile(r"anunci|divulg|public|empresa|cadastre sua|contrat|alerta", re.I)
HREF_NAO = re.compile(r"alerta|cadastr|curricul|newsletter|/vaga/|/vagas/\d|/job/|/jobs/\d", re.I)
LINK_EXATO = re.compile(r"(ver |buscar |todas as |nossas |encontre )?(vagas|oportunidades|trabalhe conosco|carreiras?|empregos?)"
                        r"( abertas| dispon[ií]veis)?", re.I)


def link_vagas(html, base):
    """Se o endereço for a página inicial do site, acha o link que leva à lista de vagas."""
    r = links_de_lista(html, base)
    return r[0] if r else None


def links_de_lista(html, base):
    """Todos os links que parecem levar à lista de vagas, do mais provável ao menos provável."""
    soup = BeautifulSoup(html, "html.parser")
    achados = []
    for a in soup.find_all("a", href=True):
        txt = " ".join(a.get_text(" ", strip=True).split())
        href = urljoin(base, a["href"])
        exato = bool(LINK_EXATO.fullmatch(txt))
        if not (3 <= len(txt) <= 40) or LINK_NAO.search(txt) or not (exato or LINK_VAGAS2.search(txt)):
            continue
        if href.startswith(("mailto:", "javascript:", "tel:")) or HREF_NAO.search(href):
            continue
        if not urlparse(href).path.strip("/") or href.split("#")[0] == base.split("#")[0]:
            continue  # raiz do site ou a própria página
        achados.append((0 if exato else 1, len(achados), href))
    vistos, saida = set(), []
    for _, _, h in sorted(achados):
        if h not in vistos:
            vistos.add(h); saida.append(h)
    return saida


GENERICO = re.compile(r"^(?:ver|veja|saiba|conhe[çc]a)\b.{0,20}|^candidat\w+.{0,20}|^detalhes?$|^mais (?:detalhes|informa[çc][õo]es)$|^inscreva.{0,15}$", re.I)


ROTULO_CARGO = re.compile(r"^(?:cargo|vaga|fun[çc][ãa]o|posi[çc][ãa]o|t[íi]tulo da vaga)\s*:?\s*$", re.I)
ROTULO_CARGO_INLINE = re.compile(r"^(?:cargo|vaga|fun[çc][ãa]o|posi[çc][ãa]o|t[íi]tulo da vaga)\s*:\s*(.{6,160})$", re.I)


def _cargo_por_rotulo(a):
    """Cartões do tipo  'Cargo: Analista Financeiro ... [VER DETALHES]': o título vem depois do rótulo, sem ser um <h*>."""
    alvo = [" ".join(str(s).split()) for s in a.find_all_previous(string=True, limit=45)]     # do mais perto para o mais longe
    alvo = [s for s in alvo if s]
    for i, s in enumerate(alvo):
        if GENERICO.match(s) and len(s) <= 40:        # botão do cartão anterior: acabou o cartão atual
            return ""
        m = ROTULO_CARGO_INLINE.match(s)
        if m:
            return m.group(1).strip()
        if ROTULO_CARGO.match(s):
            return alvo[i - 1] if i > 0 else ""       # o texto logo depois do rótulo, na ordem de leitura
    return ""


def titulo_do_cartao(a):
    """Quando o link diz só 'Ver vaga', o cargo está num título perto dele: sobe até 4 níveis e devolve (título, bloco)."""
    node = a.parent
    for _ in range(4):
        if node is None:
            break
        for h in node.find_all(["h1", "h2", "h3", "h4", "h5", "strong"]):
            t = " ".join(h.get_text(" ", strip=True).split())
            if 8 <= len(t) <= 140 and CARGO_RE.search(t):
                return t, node
        node = node.parent
    t = _cargo_por_rotulo(a)
    if 8 <= len(t) <= 140 and CARGO_RE.search(t):
        node = a.parent
        for _ in range(3):
            if node is not None and node.parent is not None and len(node.get_text(" ", strip=True)) < 400:
                node = node.parent
        return t, node
    return "", None


def motivo_titulo(t):
    """Por que um título que parece vaga foi descartado (None se nem parece vaga: menu, rodapé...)."""
    low = t.lower()
    if CONTABIL_RE.search(low):
        return "Contabilidade pura (contador / analista contábil)"
    if EXCL_RE.search(low):
        return "Cargo abaixo do seu nível (" + EXCL_RE.search(low).group(0) + ")"
    if NAO_VAGA.search(low):
        return None
    if CARGO_RE.search(low):
        return "Cargo sem relação com finanças/administração"
    return None


def proxima_pagina(html, base):
    """Acha o link 'Próxima' / '>' / '2' da paginação (None se não houver)."""
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a", href=True):
        txt = " ".join(a.get_text(" ", strip=True).split()).lower()
        rel = " ".join(a.get("rel") or []).lower()
        lab = (a.get("aria-label") or "").lower()
        if "next" in rel or re.fullmatch(r"(pr[óo]xima?( p[áa]gina)?|seguinte|next|›|»|>)", txt) or re.search(r"pr[óo]xima|next", lab):
            href = urljoin(base, a["href"])
            if not href.startswith(("javascript:", "mailto:", "#")) and href.split("#")[0] != base.split("#")[0]:
                return href
    return None


def extrair(html, base):
    """Devolve (nº de links, vagas achadas, {'candidatos': n, 'descartes': [...]})."""
    soup = BeautifulSoup(html, "html.parser")
    links = soup.find_all("a", href=True)
    achadas, vistos, descartes, candidatos = [], set(), [], 0
    for a in links:
        bruto = " ".join(a.get_text(" ", strip=True).split())
        bloco = None
        if GENERICO.match(bruto) and len(bruto) <= 40:
            tc, bloco = titulo_do_cartao(a)
            if not tc:
                continue
            bruto = tc
        if not 8 <= len(bruto) <= 260:
            continue
        txt = limpar_titulo(bruto)
        if not 8 <= len(txt) <= 140:
            continue
        n = nivel(txt)
        href = urljoin(base, a["href"])
        if not n:
            mot = motivo_titulo(txt)
            if mot:
                candidatos += 1
                if len(descartes) < 80:
                    descartes.append({"titulo": txt, "motivo": mot, "url": href})
            continue
        candidatos += 1
        if href in vistos or href.startswith(("mailto:", "javascript:", "#")):
            continue
        if not urlparse(href).path.strip("/") or href.split("#")[0].rstrip("/") == base.split("#")[0].rstrip("/"):
            if len(descartes) < 80:
                descartes.append({"titulo": txt, "motivo": "O link leva à página inicial, e não à vaga", "url": href})
            continue
        vistos.add(href)
        ctx = bloco.get_text(" ", strip=True) if bloco is not None else contexto(a, txt)
        m = DATA_RE.search(ctx)
        local, regiao = detectar_local(ctx + " " + bruto, "")
        achadas.append({"titulo": txt, "empresa": "", "url": href, "nivel": n,
                        "data": m.group(0) if m else None, "data_iso": normalizar_data(m.group(0)) if m else None,
                        "local": local, "regiao": regiao})
    return len(links), achadas, {"candidatos": candidatos, "descartes": descartes}


# --- VIP Desenvolvimento Humano: o painel de vagas é uma lista de blocos de texto (sem página própria por vaga), em várias páginas (/painel-de-vagas, /9, /18...) ---
VIPDH_BASE = "https://www.vipdh.com.br/painel-de-vagas"


def vipdh_ler_html(html):
    """Texto da página -> [{'t': título, 'c': cidade, 's': salário, 'b': bloco}]. Cada bloco: TÍTULO, 'Indique para um amigo', 'Cidade:', 'Requisitos da Vaga:', 'Escolaridade:', 'Salário:', 'Candidatar'."""
    soup = BeautifulSoup(html, "html.parser")
    for x in soup(["script", "style", "noscript"]):
        x.decompose()
    linhas = [" ".join(l.split()) for l in soup.get_text("\n").split("\n")]
    linhas = [l for l in linhas if l]
    marcas = [i for i, l in enumerate(linhas) if re.search(r"indique para um amigo", l, re.I)]
    out = []
    for n, i in enumerate(marcas):
        antes = re.sub(r"\s*indique para um amigo.*$", "", linhas[i], flags=re.I).strip()
        titulo = antes if len(antes) >= 4 else (linhas[i - 1] if i > 0 else "")
        fim = (marcas[n + 1] - (1 if len(re.sub(r"\s*indique para um amigo.*$", "", linhas[marcas[n + 1]], flags=re.I).strip()) < 4 else 0)) if n + 1 < len(marcas) else len(linhas)
        bloco = " ".join(linhas[i + 1:fim])
        cid = re.search(r"Cidade:\s*(.+?)(?:\s+Requisitos|\s+Escolaridade|\s+Sal[áa]rio|\s+Candidatar|$)", bloco, re.I)
        sal = re.search(r"Sal[áa]rio:\s*(.+?)(?:\s+Candidatar|$)", bloco, re.I)
        if titulo:
            out.append({"t": titulo.strip(" :-"), "c": (cid.group(1).strip() if cid else ""), "s": (sal.group(1).strip() if sal else ""), "b": bloco})
    return out


def vipdh_fonte(h):
    """Lê todas as páginas do painel da VIP DH. Devolve (total lido, vagas compatíveis, erro)."""
    vistos, achadas, total, paginas, erro = set(), [], 0, 0, None
    offs, i = [0], 0
    while i < len(offs) and i < 15:
        off = offs[i]
        i += 1
        url = VIPDH_BASE + (f"/{off}" if off else "")
        html = None
        for modo in ("direto", "cabecalho"):
            try:
                st, ht, _ms = baixar_modo(url, None, modo)
                if 0 < st < 400 and len(ht) > 600:
                    html = ht
                    break
            except Exception as e:  # noqa
                erro = str(e)[:80]
        if html is None:
            if off == 0:
                return total, achadas, erro or "não abriu o painel da VIP DH"
            continue
        paginas += 1
        for m in re.finditer(r"/painel-de-vagas/(\d+)", html):
            o = int(m.group(1))
            if o not in offs and o <= 200:
                offs.append(o)
        for b in vipdh_ler_html(html):
            slug = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", (b["t"] + " " + b["c"]).lower()).encode("ascii", "ignore").decode()).strip("-")
            if slug in vistos:
                continue
            vistos.add(slug)
            total += 1
            n = h["nivel"](b["t"])
            if not n:
                continue
            cid = b["c"]
            loc, reg = h["detectar_local"](cid, "")
            if reg == "?" and re.search(r"vale dos sinos|vale do sinos|grande porto alegre|regi[ãa]o metropolitana", cid, re.I):
                loc, reg = cid, "poa"
            if reg not in ("poa", "rs", "remoto"):
                continue
            desc = (("Salário: " + b["s"] + ". ") if b["s"] else "") + b["b"]
            achadas.append({"titulo": b["t"][:140], "empresa": "VIP Desenvolvimento Humano", "url": f"{VIPDH_BASE}{('/' + str(off)) if off else ''}?vaga={slug[:80]}",
                            "nivel": n, "data": None, "data_iso": None, "local": loc or cid, "regiao": reg, "descricao": desc[:1500]})
    return total, achadas, erro if not paginas else None


GUPY_APIS = [("https://portal.gupy.io/api/job-search/jobs", "jobName"),  # endereço atual (desde out/2026)
             ("https://employability-portal.gupy.io/api/v1/jobs", "jobName"),
             ("https://portal.api.gupy.io/api/v1/jobs", "name")]


def gupy():
    """Busca no portal público do Gupy. Tenta os endereços conhecidos até um responder."""
    achadas, erros, ok = {}, [], None
    hoje = dt.date.today().isoformat()
    termos = ["gerente administrativo financeiro", "gerente financeiro", "controller", "coordenador financeiro",
              "coordenador administrativo", "analista financeiro", "controladoria", "fp&a",
              "planejamento financeiro", "tesouraria", "administrativo financeiro", "gestor financeiro",
              "gerente de finanças", "finanças", "cfo", "diretor financeiro", "head de finanças"] + [c for c in PERFIL["cargos"][:6]]
    # Três varreduras: Porto Alegre, o RS inteiro (interior só vale com salário acima de R$ 12 mil) e vagas remotas de todo o Brasil
    varreduras = [({"city": "Porto Alegre", "state": "Rio Grande do Sul"}, termos, 600),
                  ({"state": "Rio Grande do Sul"}, termos[:12], 300),
                  ({"workplaceType": "remote"}, termos[:10], 300)]
    for filtro, lista_termos, limite in varreduras:
      for termo in lista_termos:
        dados = []
        for off in range(0, limite, 100):
            pagina = None
            for base, campo in ([ok] if ok else GUPY_APIS):
                try:
                    r = requests.get(base, params={campo: termo, **filtro,
                                                   "limit": 100, "offset": off},
                                     headers={"User-Agent": UA}, timeout=30)
                    if r.status_code == 200:
                        pagina, ok = r.json().get("data", []), (base, campo)
                        break
                    erros.append(f"{base.split('//')[1].split('/')[0]}: HTTP {r.status_code}")
                except Exception as e:  # noqa
                    erros.append(str(e)[:60])
            if not pagina:
                break
            dados += pagina
            if len(pagina) < 100:
                break
        for v in dados:
            url, nome = v.get("jobUrl") or v.get("url"), v.get("name") or v.get("title") or ""
            prazo = (v.get("applicationDeadline") or "")[:10]
            n = nivel(nome)
            if not url or not n or (prazo and prazo < hoje) or "internship" in (v.get("type") or ""):
                continue
            cid, uf = v.get("city") or "", v.get("state") or ""
            if v.get("workplaceType") == "remote":
                loc, reg = "Remoto", "remoto"
            else:
                loc = f"{cid} - {'RS' if 'rio grande do sul' in uf.lower() else uf}".strip(" -")
                reg = "poa" if cid.lower() in GRANDE_POA else (
                    "rs" if "rio grande do sul" in uf.lower() or uf.upper() == "RS" else ("fora" if uf else "?"))
            pub = (v.get("publishedDate") or "")[:10]
            achadas[url] = {"titulo": nome, "empresa": v.get("careerPageName") or v.get("companyName") or "",
                            "url": url, "nivel": n, "data_iso": pub or None,
                            "data": pub[8:10] + "/" + pub[5:7] + "/" + pub[:4] if pub else None,
                            "prazo": prazo or None, "local": loc, "regiao": reg, "verificada": True,
                            "descricao": (v.get("description") or "")[:3000]}
    erro = None if ok else ("; ".join(sorted(set(erros)))[:220] or "sem resposta")
    return len(achadas), list(achadas.values()), erro, (ok[0].split("//")[1] if ok else "")


# ---------- datas, dados estruturados (JobPosting) e utilitários ----------
MESES = {"jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6, "jul": 7, "ago": 8, "set": 9, "out": 10, "nov": 11, "dez": 12}
DATA_DESC = re.compile(r"(?:publicad[ao]|data de publica[çc][ãa]o|postad[ao]|divulgad[ao])\s*(?:em|:)?\s*([0-9a-zç/\. \-]{4,25})", re.I)


def hoje_brt():
    return dt.datetime.now(BRT).date()


def normalizar_data(txt, ref=None):
    """Converte '10/11/2026', '10 de nov.', 'há 3 dias', 'hoje' ou ISO em AAAA-MM-DD (ou None)."""
    if not txt or not isinstance(txt, str):
        return None
    ref = ref or hoje_brt()
    t = txt.lower().strip()
    try:
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
        if m:
            return dt.date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", t)
        if m:
            ano = int(m[3]) + (2000 if int(m[3]) < 100 else 0)
            return dt.date(ano, int(m[2]), int(m[1])).isoformat()
        m = re.search(r"(\d{1,2}) de ([a-zç]+)\.?(?: de (\d{4}))?", t)
        if m and MESES.get(m[2][:3]):
            d = dt.date(int(m[3]) if m[3] else ref.year, MESES[m[2][:3]], int(m[1]))
            if not m[3] and d > ref + dt.timedelta(days=1):
                d = d.replace(year=d.year - 1)
            return d.isoformat()
        if "hoje" in t:
            return ref.isoformat()
        if "ontem" in t:
            return (ref - dt.timedelta(days=1)).isoformat()
        m = re.search(r"h[áa] (\d+) (minutos?|horas?|dias?|semanas?|m[êe]s|meses)", t)
        if m:
            n, u = int(m[1]), m[2]
            dias = n if u.startswith("dia") else n * 7 if u.startswith("sem") else n * 30 if u.startswith("m") and not u.startswith("min") else 0
            return (ref - dt.timedelta(days=dias)).isoformat()
    except (ValueError, OverflowError):
        return None
    return None


def jsonld_vagas(html):
    """Lê o dado estruturado 'JobPosting' (o mesmo que o Google usa) quando a página tem."""
    achadas = []
    try:
        soup = BeautifulSoup(html, "html.parser")
        pilha = []
        for s in soup.find_all("script", type="application/ld+json"):
            try:
                pilha.append(json.loads(s.string or s.get_text() or ""))
            except Exception:  # noqa
                continue
        while pilha:
            d = pilha.pop()
            if isinstance(d, list):
                pilha += d
            elif isinstance(d, dict):
                tipo = d.get("@type")
                if "JobPosting" in (tipo if isinstance(tipo, list) else [tipo]):
                    achadas.append(d)
                for k in ("@graph", "itemListElement", "item"):
                    if d.get(k):
                        pilha.append(d[k])
    except Exception:  # noqa
        pass
    return achadas


def info_estruturada(html):
    for d in jsonld_vagas(html):
        org = d.get("hiringOrganization")
        empresa = org.get("name", "") if isinstance(org, dict) else (org if isinstance(org, str) else "")
        loc = d.get("jobLocation")
        loc = loc[0] if isinstance(loc, list) and loc else loc
        end = (loc or {}).get("address", {}) if isinstance(loc, dict) else {}
        cidade, uf = ("", "") if not isinstance(end, dict) else (end.get("addressLocality", ""), end.get("addressRegion", ""))
        desc = BeautifulSoup(d.get("description") or "", "html.parser").get_text(" ", strip=True)
        return {"titulo": d.get("title") or "", "empresa": empresa or "", "cidade": cidade or "", "uf": uf or "",
                "remoto": str(d.get("jobLocationType", "")).upper() == "TELECOMMUTE",
                "data_iso": normalizar_data(d.get("datePosted")), "validade": normalizar_data(d.get("validThrough")),
                "descricao": desc}
    return None


def aplicar_info(v, info):
    """Completa a vaga com empresa, data, local e descrição vindos do dado estruturado."""
    if not info:
        return
    if info["empresa"] and not v.get("empresa"):
        v["empresa"] = info["empresa"]
    if info["data_iso"] and not v.get("data_iso"):
        v["data_iso"] = info["data_iso"]
    if len(info["descricao"]) > len(v.get("descricao", "")):
        v["descricao"] = info["descricao"][:6000]
    if info["validade"] and info["validade"] < hoje_brt().isoformat():
        v["encerrada"] = True
    if v.get("regiao") in ("?", "", None):
        cid, uf = info["cidade"], info["uf"]
        uf_s = "RS" if "rio grande do sul" in uf.lower() else uf.strip()
        if info["remoto"]:
            v["local"], v["regiao"] = "Remoto", "remoto"
        elif uf_s.upper() == "RS" or (not uf_s and cid.lower() in GRANDE_POA):
            v["local"], v["regiao"] = detectar_local(f"{cid} - RS") if cid else ("RS", "rs")
        elif uf_s:
            v["local"], v["regiao"] = f"{cid} - {uf_s}".strip(" -"), "fora"


def sem_txt(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in s if unicodedata.category(c) != "Mn")).strip()


EMPRESA_VAZIA = ("", "confidencial", "empresa confidencial", "nao informada", "nao informado", "anonima", "sigilosa")


def titulo_base(s):
    """título sem código, gênero, 'PCD' e números finais (para reconhecer a mesma vaga em sites diferentes)"""
    s = re.sub(r"\([^)]*\)", " ", s or "")
    s = re.sub(r"\b(pcd|urgente|vaga afirmativa|home office|remoto|hibrido|híbrido|presencial)\b", " ", s, flags=re.I)
    s = re.sub(r"\s*[-–|]\s*[\d][\d\-./]*\s*$", " ", s)
    s = re.sub(r"\s*[-–|]\s*[A-Z]{2,5}[\d\-./]+\s*$", " ", s)
    return sem_txt(s)


def empresa_base(s):
    e = sem_txt(s)
    e = re.sub(r"\b(ltda|sa|s a|me|eireli|epp|do brasil|brasil|grupo)\b", " ", e)
    e = " ".join(e.split())
    return "" if e in EMPRESA_VAZIA else e


def cidade_base(s):
    c = sem_txt(re.split(r"\s[-–,/]\s|,", s or "")[0])
    return c


def chave_dup(v):
    """chave firme: mesmo cargo + mesma empresa + mesma cidade"""
    emp = empresa_base(v.get("empresa", ""))
    return f"{titulo_base(v['titulo'])}|{emp}|{cidade_base(v.get('local', ''))}" if emp else ""


def chave_solta(v):
    """chave sem empresa: mesmo cargo + mesma cidade (vagas de agência costumam esconder a empresa)"""
    t = titulo_base(v["titulo"])
    return f"{t}|{cidade_base(v.get('local', ''))}" if len(t) >= 8 else ""


FILLER = {"de", "da", "do", "das", "dos", "e", "para", "em", "a", "o", "na", "no", "vaga", "vagas", "com", "ao", "ou"}


def tokens_titulo(v):
    """palavras do cargo sem enchimento e sem ordem: 'Analista Financeiro Pleno' = 'Financeiro - Analista (Pleno)'"""
    t = [w for w in titulo_base(v.get("titulo", "")).split() if w not in FILLER]
    return " ".join(sorted(set(t)))


def chave_tok_emp(v):
    """mesmas palavras do cargo + mesma empresa (a cidade pode vir escrita de formas diferentes)"""
    emp, t = empresa_base(v.get("empresa", "")), tokens_titulo(v)
    return f"{t}|{emp}" if emp and len(t) >= 8 else ""


def chave_tok_cid(v):
    """mesmas palavras do cargo + mesma cidade (para vagas sem empresa conhecida)"""
    t = tokens_titulo(v)
    cid = re.sub(r"\b(e|na|da) regiao\b|\bregiao metropolitana\b", "", cidade_base(v.get("local", ""))).strip()
    return f"{t}|{cid}" if len(t) >= 8 else ""


def repetidas_aprendidas():
    """Vagas que o André marcou como repetidas no painel (repetidas.json): mesma chave 'cargo|cidade' vira um cartão só."""
    p = RAIZ / "repetidas.json"
    try:
        lista = json.loads(p.read_text("utf-8")) if p.exists() else []
        lista = lista if isinstance(lista, list) else lista.get("repetidas", [])
        out = {}
        for x in lista:
            if not isinstance(x, dict):
                continue
            fake = {"titulo": str(x.get("t", "")), "local": str(x.get("c", ""))}
            for k in (chave_solta(fake), chave_tok_cid(fake)):
                if k:
                    out[k] = x
        return out
    except Exception:
        return {}


def bloqueios_aprendidos():
    """Vagas que o André mandou 'nunca mais mostrar' ou 'link inválido' no painel (bloqueios.json): saem do painel pelo link ou por cargo+empresa+cidade."""
    p = RAIZ / "bloqueios.json"
    urls, firmes = set(), set()
    try:
        lista = json.loads(p.read_text("utf-8")) if p.exists() else []
        lista = lista if isinstance(lista, list) else lista.get("bloqueios", [])
        for x in lista:
            if not isinstance(x, dict):
                continue
            if x.get("u"):
                urls.add(str(x["u"]).split("#")[0])
            fake = {"titulo": str(x.get("t", "")), "empresa": str(x.get("e", "")), "local": str(x.get("c", ""))}
            if fake["empresa"].strip():
                k = chave_dup(fake)
                if k:
                    firmes.add(k)
    except Exception:
        pass
    return urls, firmes


# --- Fontes que o robô do GitHub não consegue ler: vão para a extensão do Chrome (que renderiza JavaScript e não é bloqueada) ---
STATUS_LE = ("OK, com vagas compatíveis", "Carregou, sem vaga compatível hoje", "Carregou, vagas descartadas pelos filtros",
             "Carregou, vagas já listadas por outra fonte", "Carregou, só vagas fora do RS")
STATUS_ILEGIVEL = ("Não lida (exige login", "Carregou sem lista de vagas", "Não achou a lista de vagas", "Abriu a página, mas sem nenhuma vaga")
HOSTS_JA_NO_COLETOR = ("indeed.", "glassdoor.", "linkedin.com", "infojobs.", "catho.", "vagas.com.br", "adzuna.", "jooble.", "careerjet.", "bne.com", "trabalhabrasil", "jobsora", "jobrapido")


def fontes_para_coletor(resultados, anterior, spam, hoje):
    """Junta o que já estava na lista com o que esta rodada viu: entra a fonte que o robô não consegue ler (bloqueio 403, página sem lista,
    JavaScript, login); sai a que o robô passou a ler. Fonte que não rodou nesta rodada mantém o que já estava. Endereço que não existe (DNS) não entra."""
    atual = {x["url"]: x for x in (anterior or []) if isinstance(x, dict) and x.get("url")}
    par_ = {_nu(x["url"]) for x in carregar_paradas()}
    atual = {u: x for u, x in atual.items() if _nu(u) not in par_}
    for r in resultados:
        url = str(r.get("url") or "")
        if r.get("tipo") != "pagina" or not url.startswith("http"):
            continue
        host = urlparse(url).netloc.lower()
        if any(h in host for h in HOSTS_JA_NO_COLETOR) or any(d and d in host for d in (spam or [])):
            atual.pop(url, None)
            continue
        st, det = str(r.get("status") or ""), str(r.get("detalhe") or "")
        if st in STATUS_LE:
            atual.pop(url, None)
        elif st.startswith(STATUS_ILEGIVEL):
            atual[url] = {"nome": r.get("nome", url)[:60], "url": url, "motivo": "o robô não achou a lista de vagas (JavaScript, login ou só página inicial)",
                          "desde": (atual.get(url) or {}).get("desde", hoje)}
        elif st == "Falhou" and ("403" in det or "bloqueio" in det.lower()) and "DNS" not in det:
            atual[url] = {"nome": r.get("nome", url)[:60], "url": url, "motivo": "o site bloqueia o robô do GitHub (HTTP 403)",
                          "desde": (atual.get(url) or {}).get("desde", hoje)}
    return sorted(atual.values(), key=lambda x: x["nome"].lower())[:90]


# ---------------------------------------------------------------------------
# FONTES PARADAS (pedido do André, 11/12): fonte que não abre NÃO é mais procurada. Ela vai para uma lista no painel
# (Auditoria > fontes) e fica parada até ele decidir: excluir de vez ou trocar o endereço. Sem decisão, ninguém mexe.
# A extensão do Chrome também respeita essa lista (lê dados/fontes_paradas.json) e avisa o robô das páginas que ela não conseguiu abrir.
# ---------------------------------------------------------------------------
PARADAS_P = RAIZ / "dados" / "fontes_paradas.json"
URLS_TODAS = set()


def _nu(u):
    return re.sub(r"^https?://(www\.)?", "", str(u or "").strip().lower()).rstrip("/")


_PARAM_VALE = {"jk", "vjk", "id", "vaga", "job", "jobid", "gh_jid", "jid", "codigo", "cod", "vagaid", "idvaga"}


def _nuc(u):
    """Endereço comparável: sem http/https, sem www, sem #, sem barra final e sem parâmetros de rastreio (utm_, ref, fbclid...); só ficam os que identificam a vaga (jk, id...)."""
    u = str(u or "").strip().split("#")[0]
    base, _, q = u.partition("?")
    base = re.sub(r"^https?://(www\.|m\.|br\.)?", "", base.lower()).rstrip("/")
    keep = [p for p in q.split("&") if p.split("=")[0].lower() in _PARAM_VALE]
    return base + ("?" + "&".join(sorted(keep)) if keep else "")


def carregar_paradas():
    try:
        return [x for x in (json.loads(PARADAS_P.read_text("utf-8")).get("fontes") or []) if isinstance(x, dict) and x.get("url")]
    except Exception:  # noqa
        return []


PARADA_DIAS = 3       # só para a fonte que falhou em 3 DIAS diferentes (antes: 2 rodadas, e há várias rodadas por dia: parou 41 fontes boas de uma vez)


def motivo_inacessivel(r, h):
    """Por que esta fonte deve parar (ou None). Bloqueio 403/login NÃO é inacessível: isso vai para o Chrome."""
    if r.get("tipo") != "pagina" or r.get("status") != "Falhou":
        return None
    det = str(r.get("detalhe") or "")
    if "Endereço não existe" in det or "nodename nor servname" in det or "Name or service not known" in det:
        return "o endereço não existe mais (DNS)"
    m = re.search(r"HTTP (\d{3})", det)
    code = int(m.group(1)) if m else 0
    if code in (404, 410):
        return f"a página não existe (HTTP {code})"
    if code in (401, 403, 429):
        return None
    if len(set((h or {}).get("falha_dias", []))) >= PARADA_DIAS:
        return f"não abriu em {PARADA_DIAS} dias seguidos" + (f" (HTTP {code})" if code else "")
    return None


def atualizar_paradas(resultado, hist_fontes, hoje):
    atual = {_nu(x["url"]): x for x in carregar_paradas()}
    for k in [k for k in atual if URLS_TODAS and k not in URLS_TODAS]:      # você excluiu ou trocou o endereço: sai da lista
        atual.pop(k, None)
    for k, x in list(atual.items()):                       # solta as paradas só por "falha passageira" que não se confirmou em dias diferentes
        if x.get("origem") == "robô" and re.match(r"não abriu em \d+ rodadas", x.get("motivo", "")):
            hh = (hist_fontes or {}).get(x["nome"]) or {}
            if len(set(hh.get("falha_dias", []))) < PARADA_DIAS:
                atual.pop(k, None)
    for r in resultado:
        mot = motivo_inacessivel(r, (hist_fontes or {}).get(r["nome"]))
        if mot and r.get("url") and _nu(r["url"]) not in atual:
            atual[_nu(r["url"])] = {"nome": r["nome"], "url": r["url"], "motivo": mot, "desde": hoje, "origem": "robô"}
    try:                                    # páginas que o Chrome (extensão) não conseguiu abrir em coletas seguidas e que o robô também não lê
        cl = json.loads((RAIZ / "dados" / "coletor_local.json").read_text("utf-8"))
        fc = json.loads((RAIZ / "dados" / "fontes_coletor.json").read_text("utf-8")).get("fontes") or []
        nao_le = {_nu(x.get("url")) for x in fc}
        for x in cl.get("fontes_falhas") or []:
            k = _nu(x.get("url"))
            if k in URLS_TODAS and k in nao_le and k not in atual:
                atual[k] = {"nome": x.get("nome") or x["url"], "url": x["url"], "motivo": x.get("motivo") or "o Chrome não conseguiu abrir", "desde": hoje, "origem": "chrome"}
    except Exception:  # noqa
        pass
    lista = sorted(atual.values(), key=lambda x: x["nome"].lower())
    try:
        (RAIZ / "dados").mkdir(exist_ok=True)
        PARADAS_P.write_text(json.dumps({"gerado_em": hoje, "fontes": lista}, ensure_ascii=False, indent=1), "utf-8")
    except Exception:  # noqa
        pass
    return lista


def _ler(html, final):
    info = info_estruturada(html)
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "nav", "footer", "header"]):
        t.decompose()
    return True, " ".join(soup.get_text(" ", strip=True).split())[:6000], info, final


def verificar(url, browser=None, fb=None):
    """Abre o link da vaga e devolve (abre?, texto, dado estruturado JobPosting, endereço final).
    Se o site bloquear robô (403) ou entregar página vazia, tenta de novo com o navegador (limite fb['max'] por lote)."""
    ruim = False
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=15)
        ctype = r.headers.get("content-type", "").lower()
        if r.status_code < 400 and "html" not in ctype:
            return True, "", None, r.url
        if r.status_code < 400:
            if "charset" not in ctype:
                r.encoding = "utf-8"
            res = _ler(r.text, r.url)
            if len(res[1]) >= 200 or res[2]:
                return res
        ruim = True
    except Exception:
        ruim = True
    if ruim and browser and fb is not None and fb["n"] < fb["max"]:
        fb["n"] += 1
        try:
            st, html, _ = baixar(url, browser)
            if 0 < st < 400:
                return _ler(html, url)
        except Exception:
            pass
    return False, "", None, ""


def auditar_link(v, final, info, texto):
    """Confere se o link leva mesmo à página da vaga (e não à página inicial, ao login ou a uma lista)."""
    if not v.get("verificada"):
        v["link_status"] = "nao_abre"
        return
    caminho = urlparse(final or v["url"]).path.strip("/").lower()
    if not caminho:
        v["link_status"] = "geral"                      # o link caiu na página inicial do site
    elif re.search(r"login|signin|entrar|acesso|auth|cadastr", caminho):
        v["link_status"] = "login"
    else:
        palavras = [w for w in sem_txt(v["titulo"]).split() if len(w) > 3][:3]
        corpo = sem_txt((texto or "")[:6000])
        achou_info = bool(info and info.get("titulo") and sem_txt(info["titulo"]).split()[:2] == sem_txt(v["titulo"]).split()[:2])
        v["link_status"] = "ok" if (achou_info or (palavras and all(w in corpo for w in palavras))) else "incerto"


SAL_CTX = re.compile(r"(?:sal[áa]rio|remunera[çc][ãa]o|faixa salarial|proventos|ganhos|bruto\s+mensal|mensal\s+bruto)[^\n]{0,60}|"
                     r"R\$\s*[\d.]+(?:,\d{2})?(?:\s*(?:a|à|até|-|–)\s*R\$\s*[\d.]+(?:,\d{2})?)?\s*(?:brutos?\s*)?(?:mensais|por\s+m[eê]s|ao\s+m[eê]s|/\s*m[eê]s|mensal\b)", re.I)      # também "R$ 8.000 por mês", "bruto mensal"
SAL_VAL = re.compile(r"R\$\s*([\d]{1,3}(?:\.\d{3})+|\d{4,6})(?:,\d{2})?(?:\s*(?:a|à|até|-|–)\s*(?:R\$\s*)?([\d]{1,3}(?:\.\d{3})+|\d{4,6}))?|(\d{1,3})\s*(?:mil|k)\b", re.I)
PCD_RE = re.compile(r"\bpcd\b|pessoas? com defici[êe]ncia|vagas? exclusivas? (?:para )?(?:pessoas? com )?(?:pcd|defici)", re.I)


def salario_max(texto):
    """Maior valor mensal citado perto de 'salário/remuneração'. Devolve número (R$) ou None se a vaga não informa."""
    achados = []
    for m in SAL_CTX.finditer(texto or ""):
        for x in SAL_VAL.finditer(m.group(0)):
            try:
                if x.group(3):
                    val = int(x.group(3)) * 1000
                else:
                    val = max(int(g.replace(".", "")) for g in (x.group(1), x.group(2)) if g)
            except ValueError:
                continue
            if 1000 <= val <= 200000:
                achados.append(val)
    return max(achados) if achados else None


def competencias(texto):
    return [k for k, rx in COMP_RE.items() if rx.search(texto)]


def termo_cargo(t, lista):
    return next((x for x in lista if x in t), "")


ENCERRADA_RE = re.compile(
    r"(?:esta\s+)?vaga\s+(?:j[aá]\s+)?(?:foi\s+|est[aá]\s+)?(?:encerrada|preenchida|expirada|fechada)|"
    r"inscri[cç][oõ]es?\s+(?:j[aá]\s+)?(?:foram\s+|est[aã]o\s+)?encerradas?|"
    r"n[aã]o\s+(?:est[aá]\s+mais\s+)?aceita(?:ndo)?\s+(?:mais\s+)?candidaturas|"
    r"no\s+longer\s+accepting|this\s+job\s+is\s+no\s+longer|oportunidade\s+encerrada|processo\s+seletivo\s+encerrado", re.I)
EVERGREEN_RE = re.compile(r"banco\s+de\s+(?:talentos|curr[ií]culos)|cadastro\s+reserva|talent\s+pool|oportunidades?\s+futuras?|"
                          r"cadastre[- ]se\s+(?:no|em)\s+(?:nosso\s+)?banco", re.I)


def vaga_parada(v, h, dia):
    """Risco de a vaga estar parada/fantasma (0-100). Sinais: tempo aberta, repostada com outro endereço, texto de banco de
    talentos/cadastro reserva, descrição vazia. É ordem para conferir, não prova de que a vaga é falsa."""
    pontos, sinais = 0, []
    hoje = dt.date.fromisoformat(dia)
    idade = 0
    for d in (v.get("data_iso"), h.get("primeira")):
        try:
            idade = max(idade, (hoje - dt.date.fromisoformat(d)).days) if d else idade
        except ValueError:
            pass
    if idade >= 90:
        pontos += 40; sinais.append(f"aberta há {idade} dias")
    elif idade >= 60:
        pontos += 30; sinais.append(f"aberta há {idade} dias")
    elif idade >= 30:
        pontos += 15; sinais.append(f"aberta há {idade} dias")
    if v.get("ja_vista_em"):
        d = v["ja_vista_em"]
        pontos += 25; sinais.append(f"a mesma vaga já tinha aparecido em {d[8:10]}/{d[5:7]} com outro endereço")
    desc = v.get("descricao") or ""
    if EVERGREEN_RE.search((v.get("titulo") or "") + " " + desc[:2500]):
        pontos += 35; sinais.append("parece banco de talentos ou cadastro reserva")
    if desc and len(desc) < 300 and v.get("link_status") != "alerta":
        pontos += 10; sinais.append("descrição muito curta")
    nivel = "alto" if pontos >= 60 else "médio" if pontos >= 30 else "baixo"
    return {"pontos": min(pontos, 100), "nivel": nivel, "sinais": sinais}


def termometro_vaga(v):
    """Temperatura de confiança da vaga (0-100): quente = parece real e atual, fria = confira antes de gastar tempo."""
    pontos, bons, ruins = 60, [], []
    ls = v.get("link_status")
    if ls == "ok":
        pontos += 20; bons.append("link conferido pelo robô")
    elif ls == "nao_abre":
        pontos -= 30; ruins.append("o link não abriu para o robô")
    elif ls == "incerto":
        ruins.append("link não confirmado")
    if v.get("verificada") or v.get("lida"):
        pontos += 5; bons.append("o robô leu a página da vaga")
    emp = (v.get("empresa") or "").strip().lower()
    if not emp or "confidencial" in emp:
        pontos -= 10; ruins.append("empresa não informada")
    else:
        pontos += 5; bons.append("empresa informada")
    if v.get("salario_max") is not None:
        pontos += 5; bons.append("salário informado")
    pr = v.get("parada") or {}
    if pr.get("pontos"):
        pontos -= int(pr["pontos"] * 0.6); ruins += pr.get("sinais", [])
    elif v.get("data_iso"):
        pontos += 10; bons.append("publicada há pouco tempo")
    pontos = max(0, min(100, pontos))
    return {"pontos": pontos, "nivel": "quente" if pontos >= 70 else "morna" if pontos >= 40 else "fria", "bons": bons, "ruins": ruins}


def termometro_sites(lista, hist, dia):
    """Temperatura de cada site, com dados do próprio robô: links que abrem, vagas paradas, frescor e se o site abre."""
    grupos = {}
    for v in lista:
        grupos.setdefault((v.get("fonte") or "?").split(" – ")[0], []).append(v)
    hoje = dt.date.fromisoformat(dia)
    saida = []
    for nome, vs in grupos.items():
        testados = [v for v in vs if v.get("link_status") in ("ok", "incerto", "nao_abre")]
        ok = sum(1 for v in testados if v["link_status"] == "ok")
        paradas = sum(1 for v in vs if (v.get("parada") or {}).get("nivel") in ("médio", "alto"))
        recentes = 0
        for v in vs:
            try:
                recentes += (hoje - dt.date.fromisoformat(v["data_iso"])).days <= 14 if v.get("data_iso") else 0
            except ValueError:
                pass
        falhas = max([(hist.get("fontes", {}).get(f, {}) or {}).get("falhas", 0)
                      for f in {v.get("fonte") for v in vs}] or [0])
        partes = []                      # (peso, valor 0-1)
        if len(testados) >= 3:
            partes.append((35, ok / len(testados)))
        partes.append((25, 1 - paradas / len(vs)))
        partes.append((20, recentes / len(vs)))
        partes.append((20, 1.0 if falhas == 0 else 0.6 if falhas < 3 else 0.2))
        pontos = round(100 * sum(p * x for p, x in partes) / sum(p for p, _ in partes))
        nivel = "sem dados" if len(vs) < 3 else "quente" if pontos >= 70 else "morno" if pontos >= 40 else "frio"
        saida.append({"nome": nome, "vagas": len(vs), "links_ok": ok, "links_testados": len(testados), "paradas": paradas,
                      "recentes": recentes, "falhas": falhas, "pontos": pontos, "nivel": nivel})
    saida.sort(key=lambda x: (x["nivel"] == "sem dados", -x["pontos"], -x["vagas"]))
    return saida


RITMO_MIN_RODADAS = 12     # rodadas de observação antes de mudar o ritmo de uma fonte (~3 dias)
RITMO_FRIA_DIAS = 14       # sem trazer nenhuma vaga há tantos dias = fria
RITMO_MORNA_TAXA = 0.25    # média de vagas por rodada abaixo disso = morna
RITMO_RESUMO = {"quente": 0, "morna": 0, "fria": 0, "puladas": 0, "descansando": []}


def ritmo_fonte(f, h):
    """quente = roda em toda rodada; morna = só na rodada do meio-dia e na madrugada; fria = só na madrugada.
    Só muda depois de RITMO_MIN_RODADAS rodadas de observação. Fontes suas (Minhas fontes), alertas e APIs sempre rodam."""
    if f.get("tipo") != "pagina" or f.get("minha_lista") or f.get("grupo") in ("Minhas fontes", "Alerta por e-mail"):
        return "quente"
    rod, tot = h.get("rodadas", 0), h.get("vagas_total", 0)
    if rod < RITMO_MIN_RODADAS:
        return "quente"
    if tot == 0:
        return "fria" if h.get("leu", 0) >= RITMO_MIN_RODADAS else "morna"     # nunca leu a lista: não dá para dizer que está sem vaga
    ult = h.get("ultima_vaga")
    if ult:
        try:
            if (hoje_brt() - dt.date.fromisoformat(ult)).days >= RITMO_FRIA_DIAS:
                return "fria"
        except ValueError:
            pass
    return "morna" if tot / rod < RITMO_MORNA_TAXA else "quente"


def descansar_agora(rit):
    """A madrugada (PROFUNDO) roda tudo; de dia a fria descansa e a morna só roda por volta do meio-dia (BRT)."""
    if PROFUNDO or rit == "quente":
        return False
    if rit == "morna":
        return not (11 <= dt.datetime.now(BRT).hour <= 13)
    return True


AUSENCIAS_MAX = 3      # rodadas seguidas sem aparecer na lista da própria fonte (que abriu normalmente) = encerrada
ENCERRADAS_DIAS = 30   # quanto tempo a vaga encerrada fica visível na lista "Encerradas"


def pontuar(v):
    """Nota 0–100 = cargo (40) + competências (35) + local (15) + atualidade (10). Regra fixa, sem 'achismo'."""
    alvo = v.get("cargo_alvo")
    c_cargo = 40 if alvo else 22
    c_comp = min(35, round(35 * len(v.get("comp", [])) / 6)) if v.get("lida") else 12
    if v.get("lida") and PERFIL["competencias"] and v.get("comp"):
        cob = len(set(v["comp"]) & set(PERFIL["competencias"])) / len(v["comp"])
        c_comp = round(35 * (0.5 * min(1, len(v["comp"]) / 6) + 0.5 * cob))
    c_local = {"poa": 15, "rs": 11, "remoto": 10}.get(v.get("regiao"), 9)
    c_data = 4
    if v.get("data_iso"):
        try:
            d = (hoje_brt() - dt.date.fromisoformat(v["data_iso"])).days
            c_data = 10 if d <= 7 else 7 if d <= 30 else 3 if d <= 45 else 0
        except ValueError:
            pass
    v["nota"] = c_cargo + c_comp + c_local + c_data
    v["nota_det"] = {"cargo": c_cargo, "competencias": c_comp, "local": c_local, "atualidade": c_data}
    return v["nota"]


LISTA_RE = re.compile(r"^\s*(?:\d+\s+)?(?:vagas?\s*(?::|(?:de|para|em)\b)|tudo\s+sobre\s+o\s+cargo|empregos?\s+(?:de|para|em)\b|sal[aá]rios?\s+(?:do|da|de|para|m[eé]dio)\b|quanto\s+ganha|ofertas?\s+de\s+emprego)", re.I)
LISTA_URL_RE = re.compile(r"glassdoor\.[a-z.]+/(?:Sal(?:[aá]|%C3%A1)rios|Salary|Vaga/[^?]*-empregos-)", re.I)
VAGA_VELHA_DIAS = 45       # vaga com data de publicação mais antiga que isso sai da lista
HOSTS_NAO_TESTAR = ("glassdoor.", "linkedin.com", "indeed.")      # bloqueiam o robô (Cloudflare/login): o link é conferido pelo Chrome, não pelo GitHub


def avaliar(v):
    """Cruza a vaga com as competências do currículo, calcula a nota e explica o porquê."""
    desc = v.get("descricao", "")
    v["comp"] = competencias(v.get("titulo", "") + " " + desc)
    v["lida"] = len(desc) > 300
    if PERFIL["competencias"] and v["comp"]:
        tem = [c for c in v["comp"] if c in PERFIL["competencias"]]
        v["cv"] = {"pede": len(v["comp"]), "tem": tem, "falta": [c for c in v["comp"] if c not in tem]}
    v.setdefault("verificada", None)
    if not v.get("data_iso") and desc:
        m = DATA_DESC.search(desc[:4000])
        if m:
            v["data_iso"] = normalizar_data(m.group(1))
    t = v.get("titulo", "").lower()
    if desc and ENCERRADA_RE.search(desc[:3000]):
        v["encerrada"] = True
        v["encerrada_motivo"] = "a própria página diz que a vaga foi encerrada"
    v["cargo_alvo"] = v["nivel"] == "Alta" and not (v["lida"] and not v["comp"])
    nota = pontuar(v)
    v["nivel"] = "Alta" if nota >= 80 else "Média"
    base = termo_cargo(t, ALTA) or termo_cargo(t, MEDIA)
    d = v["nota_det"]
    v["porque"] = (("cargo-alvo" if v["cargo_alvo"] else "cargo parecido") + f" “{base}” ({d['cargo']}/40)"
                   + (f"; descrição cita {len(v['comp'])} competências suas ({d['competencias']}/35)" if v["lida"]
                      else "; só o título foi lido, sem descrição (competências 12/35)")
                   + f"; local {d['local']}/15; atualidade {d['atualidade']}/10")
    v["descartar"] = ""
    idade = None
    if v.get("data_iso"):
        try:
            idade = (hoje_brt() - dt.date.fromisoformat(v["data_iso"])).days
        except ValueError:
            pass
    sal = salario_max(v.get("titulo", "") + " \n" + desc)
    v["salario_max"] = sal
    v["salario_aviso"] = bool(sal is None and v.get("regiao") == "rs")   # interior do RS sem salário informado
    if LISTA_RE.search(v.get("titulo", "")) or LISTA_URL_RE.search(v.get("url", "")):
        v["descartar"] = "Não é uma vaga: é página de lista de vagas ou de salários"
    elif idade is not None and idade > VAGA_VELHA_DIAS:
        v["descartar"] = f"Vaga publicada há {idade} dias (limite {VAGA_VELHA_DIAS})"
    elif v.get("link_status") == "geral":
        v["descartar"] = "O link leva à página inicial do site, e não à vaga"
    elif v.get("encerrada"):
        v["descartar"] = "Vaga encerrada (" + (v.get("encerrada_motivo") or "prazo de inscrição vencido") + ")"
    elif CRC_RE.search(desc):
        v["descartar"] = "Exige ser contador (registro no CRC)"
    elif PCD_RE.search(v.get("titulo", "")) or re.search(r"exclusiv[ao]s? (?:para )?(?:pessoas? com defici|pcd)", desc, re.I):
        v["descartar"] = "Vaga exclusiva para PCD"
    elif sal is not None and v.get("regiao") == "rs" and sal < SAL_INTERIOR:
        v["descartar"] = f"Interior do RS com salário até R$ {sal:,}".replace(",", ".") + f" (só vale acima de R$ {SAL_INTERIOR // 1000} mil)"
    elif sal is not None and v.get("regiao") != "rs" and sal < SAL_MIN:
        v["descartar"] = f"Salário até R$ {sal:,}".replace(",", ".") + f" (abaixo de R$ {SAL_MIN // 1000} mil)"
    elif nota < NOTA_MIN:
        v["descartar"] = f"Nota {nota} abaixo do mínimo {NOTA_MIN}"


def variantes(url):
    """Endereços alternativos para quando o principal não abre: com ou sem www e http."""
    u = urlparse(url)
    alt = u.netloc[4:] if u.netloc.startswith("www.") else "www." + u.netloc
    vs = [u._replace(netloc=alt).geturl()]
    if u.scheme == "https":
        vs += [u._replace(scheme="http").geturl(), u._replace(scheme="http", netloc=alt).geturl()]
    return vs


# ---------------------------------------------------------------------------
# APRENDIZADO POR FONTE: o robô não desiste no primeiro erro. Tenta formas diferentes de abrir a página,
# guarda qual funcionou, qual erro deu e onde fica a lista de vagas (dados/aprendizado.json), e na rodada
# seguinte começa pelo que aprendeu. Só sugere excluir uma fonte depois de DIAS_APRENDER dias de observação.
# ---------------------------------------------------------------------------
DIAS_APRENDER = 5
REP_RESUMO = {}
PROFUNDO = os.environ.get("PROFUNDO") == "1"   # rodada da madrugada (02h–05h): mais tentativas, mais resgate
MODOS = ["navegador", "direto", "cabecalho"]     # formas de abrir a página (além das variantes de endereço)
ORCAMENTO_S = 90                                  # tempo máximo tentando abrir UMA página
TODAS_URLS = []                                   # páginas de todas as fontes (a busca por plataformas usa para descobrir empresas)
MEM = {}                                          # memória carregada de dados/aprendizado.json
CTX = {"nome": None, "eventos": [], "melhor": None}


def tipo_erro(status=0, exc=None, vazia=False):
    if exc is not None:
        t = str(exc).lower()
        if "timeout" in t or "timed out" in t:
            return "Demorou demais (timeout)"
        if "ssl" in t or "certificate" in t:
            return "Certificado/SSL"
        if "name or service" in t or "resolve" in t or "err_name_not_resolved" in t:
            return "Endereço não existe (DNS)"
        if "connection" in t or "err_connection" in t:
            return "Conexão recusada"
        return "Erro de rede: " + str(exc).split("\n")[0][:50]
    if vazia:
        return "Página vazia (provável JavaScript)"
    if status in (401, 403, 429):
        return f"HTTP {status} (bloqueio ao robô)"
    if status in (404, 410):
        return f"HTTP {status} (endereço mudou)"
    if status >= 500:
        return f"HTTP {status} (site com problema)"
    return f"HTTP {status}"


def _evento(modo, url, ok, erro=None):
    if len(CTX["eventos"]) < (30 if PROFUNDO else 14):
        CTX["eventos"].append({"modo": modo, "url": url[:90], "ok": ok, "erro": erro})


def baixar_modo(url, browser, modo):
    if modo == "navegador":
        if not browser:
            raise RuntimeError("sem navegador")
        return baixar(url, browser)
    if modo == "direto":
        return baixar(url, None)
    t0 = time.time()
    cab = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
           "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.5", "Referer": "https://www.google.com/",
           "Upgrade-Insecure-Requests": "1"}
    r = requests.get(url, headers=cab, timeout=30)
    if "charset" not in r.headers.get("content-type", "").lower():
        r.encoding = "utf-8"
    return r.status_code, r.text, int((time.time() - t0) * 1000)


def baixar_com_variantes(url, browser):
    """Abre a página tentando formas diferentes (a que funcionou da última vez vem primeiro) e variantes de endereço.
    Devolve (status, html, ms, endereço usado). Cada tentativa fica registrada para o aprendizado."""
    t0 = time.time()
    mem = MEM.get(CTX["nome"], {}) if CTX["nome"] else {}
    modos = [m for m in MODOS if m != "navegador" or browser]
    if mem.get("melhor") in modos:
        modos.remove(mem["melhor"])
        modos.insert(0, mem["melhor"])
    melhor_resp, ultimo = None, None
    for ie, u in enumerate([url] + variantes(url)):
        for modo in (modos if ie == 0 else modos[:1]):
            if time.time() - t0 > ORCAMENTO_S:
                break
            try:
                st, html, ms = baixar_modo(u, browser, modo)
            except Exception as e:  # noqa
                ultimo = e
                _evento(modo, u, False, tipo_erro(exc=e))
                continue
            vazia = 0 < st < 400 and len(html) < 600
            if 0 < st < 400 and not vazia:
                _evento(modo, u, True)
                if PROFUNDO and ie == 0:
                    # madrugada: testa TODAS as formas de abrir (acertos e erros ficam registrados) e guarda a mais rápida
                    ok_modos = {modo: (st, html, ms, u)}
                    for outro in modos:
                        if outro == modo:
                            continue
                        try:
                            st2, h2, ms2 = baixar_modo(u, browser, outro)
                        except Exception as e2:  # noqa
                            _evento(outro, u, False, tipo_erro(exc=e2))
                            continue
                        if 0 < st2 < 400 and len(h2) >= 600:
                            _evento(outro, u, True)
                            ok_modos[outro] = (st2, h2, ms2, u)
                        else:
                            _evento(outro, u, False, tipo_erro(status=st2, vazia=0 < st2 < 400))
                    # escolhe pelo CONTEÚDO, não só pela velocidade: site em JavaScript (ex.: Morbach) abre "direto" só com a casca da página;
                    # o navegador desenha a lista. Vence o modo que entrega bem mais links; empate -> o mais rápido.
                    def _links(k):
                        return len(re.findall(r"<a\s", ok_modos[k][1] or "", re.I))
                    rapido = min(ok_modos, key=lambda k: ok_modos[k][2])
                    mm = rapido
                    rico = max(ok_modos, key=lambda k: (_links(k), -ok_modos[k][2]))
                    if rico != rapido and _links(rico) >= _links(rapido) + 10 and _links(rico) >= 1.3 * max(1, _links(rapido)):
                        mm = rico
                    CTX["melhor"] = mm
                    CTX["modos_ok"] = sorted(ok_modos)
                    return ok_modos[mm]
                CTX["melhor"] = modo
                return st, html, ms, u
            _evento(modo, u, False, tipo_erro(status=st, vazia=vazia))
            if melhor_resp is None or 0 < st < 400:
                melhor_resp = (st, html, ms, u)
    if melhor_resp:
        return melhor_resp
    raise ultimo or RuntimeError("sem resposta")


def pausada(f, hist_fontes, hoje):
    """Não pausa mais nenhuma fonte: o robô continua tentando e aprendendo. (Pedido do André, 28/11.)"""
    return None


def veredito(m):
    n = len(m["dias"])
    if m.get("aceitos", 0) > 0:
        return "ok", "Funcionando: já trouxe vagas compatíveis"
    if n < DIAS_APRENDER:
        return "aprendendo", f"Aprendendo (dia {n} de {DIAS_APRENDER})"
    if m.get("lidas_ok", 0) == 0:
        return "ajuda", f"Não abre há {n} dias, mesmo tentando várias formas: preciso da sua ajuda"
    if m.get("dias_lista", 0) == 0:
        return "ajuda", f"Abre, mas não achei a lista de vagas em {n} dias (JavaScript ou login?): preciso da sua ajuda"
    if m.get("dias_lista", 0) >= DIAS_APRENDER:
        return "excluir", f"Lista lida em {m['dias_lista']} dias e nenhuma vaga compatível: sugiro excluir"
    return "observando", "Em observação"


def aprende(r):
    """Fonte que entra na memória de aprendizado: páginas e também sites antes marcados só como alerta que o robô agora tenta."""
    return r.get("tipo") == "pagina" or (r.get("tipo") == "alerta" and r.get("prof") is not None)


def atualizar_aprendizado(mem, resultado, dia):
    """Soma o que cada fonte mostrou nesta rodada à memória: erros, o que funcionou, onde está a lista, lições."""
    d_br = f"{dia[8:10]}/{dia[5:7]}"
    for r in resultado:
        if not aprende(r) or r["status"].startswith(("Não rodou", "Pausada")):
            continue
        m = mem.setdefault(r["nome"], {"primeiro": dia, "dias": [], "rodadas": 0, "lidas_ok": 0, "dias_lista": 0,
                                       "candidatos": 0, "aceitos": 0, "erros": {}, "licoes": [], "dias_lista_set": []})
        if dia not in m["dias"]:
            m["dias"] = (m["dias"] + [dia])[-60:]
        m["rodadas"] += 1
        obs, prof = r.get("obs") or {}, r.get("prof") or {}
        ev = obs.get("eventos", [])
        falhas = [e for e in ev if not e["ok"]]
        for e in falhas:
            reg = m["erros"].setdefault(e["erro"], {"n": 0})
            reg["n"] += 1
            reg["ultimo"] = dia
        if r["status"] != "Falhou" and prof.get("links", 0) > 0:
            m["lidas_ok"] += 1
        m["candidatos"] += prof.get("candidatos", 0)
        m["aceitos"] += prof.get("aceitos", 0)
        if prof.get("chegou_lista") and dia not in m["dias_lista_set"]:
            m["dias_lista_set"] = (m["dias_lista_set"] + [dia])[-60:]
        m["dias_lista"] = len(m["dias_lista_set"])
        novas = []
        melhor = obs.get("melhor")
        if melhor and melhor != m.get("melhor"):
            if falhas:
                novas.append(f"{d_br}: falhou ({falhas[0]['erro']}) e funcionou no modo “{melhor}” → agora começo por ele")
            m["melhor"] = melhor
        elif falhas and melhor:
            novas.append(f"{d_br}: {falhas[0]['erro']}; outra forma de abrir resolveu")
        if r["status"] == "Falhou" and falhas:
            novas.append(f"{d_br}: ainda falha ({falhas[-1]['erro']}) depois de {len(ev)} tentativa(s) com formas diferentes")
        if r.get("resgate_feito"):
            m["resgate_em"] = dia
            m["resgate_achou"] = bool(r.get("resgate"))
            if PROFUNDO and not r.get("resgate") and r["status"] == "Falhou":
                novas.append(f"{d_br}: madrugada testou resgate (sitemap, busca na web, nome da empresa) e não achou a lista")
        if obs.get("modos_ok") is not None:
            m["modos_ok"] = obs["modos_ok"]
        lu = r.get("lista_url")
        if lu and lu != m.get("lista_url"):
            novas.append(f"{d_br}: achei a lista de vagas em {lu[:80]} → próxima vez abro direto")
            m["lista_url"] = lu
        for t in novas:
            if t not in m["licoes"]:
                m["licoes"] = (m["licoes"] + [t])[-6:]
    return mem


def resumo_aprendizado(mem, resultado):
    nomes = {r["nome"]: r for r in resultado if aprende(r)}
    lista, cont = [], {"ok": 0, "aprendendo": 0, "ajuda": 0, "excluir": 0, "observando": 0}
    for nome, m in mem.items():
        if nome not in nomes:
            continue
        r = nomes[nome]
        cat, txt = veredito(m)
        cont[cat] += 1
        top = sorted(m["erros"].items(), key=lambda kv: -kv[1]["n"])[:2]
        lista.append({"nome": nome, "url": r.get("url", ""), "grupo": r.get("grupo", ""), "minha_lista": r.get("minha_lista", False),
                      "cat": cat, "veredito": txt, "dias": len(m["dias"]), "rodadas": m["rodadas"], "melhor": m.get("melhor", ""),
                      "lista_url": m.get("lista_url", ""), "erros": [f"{k} ×{v['n']}" for k, v in top], "licoes": m["licoes"][-3:]})
    ordem = {"ajuda": 0, "excluir": 1, "observando": 2, "aprendendo": 3, "ok": 4}
    lista.sort(key=lambda x: (ordem[x["cat"]], x["nome"]))
    return {"resumo": cont, "lista": lista, "dias_regra": DIAS_APRENDER,
            "dia_max": max([x["dias"] for x in lista] or [0])}


CAMINHOS = ["vagas", "oportunidades", "trabalhe-conosco", "carreiras", "vagas-de-emprego", "empregos"]


def titulo_pagina(html):
    try:
        t = BeautifulSoup(html, "html.parser").title
        return " ".join(t.get_text(" ", strip=True).split())[:90] if t else ""
    except Exception:  # noqa
        return ""


def amostra_links(html, base, n=6):
    """Primeiros links com texto de cargo que o robô viu na página (para a auditoria)."""
    out = []
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        t = " ".join(a.get_text(" ", strip=True).split())
        if 8 <= len(t) <= 120 and CARGO_RE.search(t.lower()):
            out.append({"t": t[:80], "u": urljoin(base, a["href"])[:160]})
            if len(out) >= n:
                break
    return out


RE_LISTA = re.compile(r"vaga|carreira|trabalhe|oportunidade|career|job|emprego|talent|recrut|selecao|seleção", re.I)
HOSTS_NAO = ("linkedin.", "indeed.", "glassdoor.", "infojobs.", "catho.", "vagas.com.br", "facebook.", "instagram.", "youtube.",
             "twitter.", "x.com", "wikipedia.", "jooble.", "adzuna.", "jobrapido.", "talent.com", "google.", "bing.", "duckduckgo.")


def _loc_xml(txt):
    return re.findall(r"<loc>\s*(?:<!\[CDATA\[)?\s*(https?://[^<\s\]]+)", txt)


def sitemap_vagas(raiz, limite=12):
    """Lê robots.txt e sitemap.xml do site e devolve endereços que parecem página de vagas/carreiras (mais curtos primeiro)."""
    cand = []
    try:
        rb = requests.get(raiz + "/robots.txt", headers={"User-Agent": UA}, timeout=10)
        if rb.status_code == 200:
            cand += re.findall(r"(?im)^sitemap:\s*(\S+)", rb.text)
    except Exception:  # noqa
        pass
    cand += [raiz + "/sitemap.xml", raiz + "/sitemap_index.xml", raiz + "/wp-sitemap.xml"]
    achados, vistos, fila = [], set(), cand[:5]
    while fila and len(vistos) < 8:
        sm = fila.pop(0)
        if sm in vistos:
            continue
        vistos.add(sm)
        try:
            rr = requests.get(sm, headers={"User-Agent": UA}, timeout=12)
            if rr.status_code != 200:
                continue
        except Exception:  # noqa
            continue
        for u in _loc_xml(rr.text[:2_000_000])[:3000]:
            if u.lower().endswith(".xml") or ".xml?" in u.lower():
                if len(fila) < 4 and (RE_LISTA.search(u) or len(vistos) < 3):
                    fila.append(u)
            elif RE_LISTA.search(urlparse(u).path):
                achados.append(u)
    achados = sorted(dict.fromkeys(achados), key=lambda x: (len(urlparse(x).path), x))
    return achados[:limite]


def busca_na_web(consulta, host=None, limite=6):
    """Pergunta ao DuckDuckGo (sem chave). Com host, devolve só resultados desse site; sem host, de qualquer site."""
    try:
        rr = requests.get("https://html.duckduckgo.com/html/", params={"q": consulta}, headers={"User-Agent": UA}, timeout=15)
        if rr.status_code != 200:
            return []
    except Exception:  # noqa
        return []
    saida = []
    for u in re.findall(r"uddg=([^&\"']+)", rr.text):
        u = unquote(u)
        h = urlparse(u).netloc.lower().replace("www.", "")
        if not u.startswith("http") or any(x in h for x in HOSTS_NAO):
            continue
        if host and not (h == host or h.endswith("." + host)):
            continue
        if u not in saida:
            saida.append(u)
    return saida[:limite]


def resgate_urls(f, base_url, visitadas):
    """Quando a página cadastrada não leva à lista de vagas: sitemap do site, busca na web restrita ao site e,
    se o site mudou de endereço, busca pelo nome da empresa. Devolve [(endereço, descrição do passo)]."""
    u = urlparse(base_url or f["url"])
    host = u.netloc.lower().replace("www.", "")
    raiz = f"{u.scheme}://{u.netloc}"
    out = []
    for x in sitemap_vagas(raiz):
        out.append((x, "resgate: sitemap do site"))
    q = f'site:{host} vagas OR carreiras OR "trabalhe conosco" OR oportunidades'
    for x in busca_na_web(q, host=host):
        out.append((x, "resgate: busca na web (site:)"))
    nome = re.sub(r"\s*[–-].*$", "", f.get("nome", "")).strip()
    toks = [t for t in re.findall(r"[a-z0-9]{4,}", sem_acento_min(nome)) if t not in ("vagas", "carreiras", "trabalhe", "conosco")]
    if nome:
        for x in busca_na_web(f"{nome} vagas trabalhe conosco Porto Alegre", limite=8):
            h = urlparse(x).netloc.lower().replace("www.", "")
            if h != host and any(t in h for t in toks):
                out.append((x, "resgate: endereço novo achado pelo nome da empresa"))
    vistos, final = set(), []
    for x, p in out:
        k = x.split("#")[0]
        if k not in vistos and k not in visitadas:
            vistos.add(k)
            final.append((x, p))
    return final


def explorar(f, browser, r):
    """Abre a fonte e, se for a página inicial, procura a lista de vagas (até 3 links, 2 saltos e caminhos comuns).
    Registra a trilha percorrida em r['trilha'] para a auditoria."""
    trilha, visitadas, achadas = [], set(), []
    estado = {"melhor": None}

    def visitar(url, tipo):
        status, html, ms, usada = baixar_com_variantes(url, browser)
        visitadas.add(usada.split("#")[0])
        n_links, ach, pr = extrair(html, usada)
        trilha.append({"passo": tipo, "url": usada, "status": status, "links": n_links, "candidatos": pr["candidatos"],
                       "aceitos": len(ach), "titulo": titulo_pagina(html), "amostra": amostra_links(html, usada), "ms": ms})
        return status, html, usada, n_links, ach, pr

    erro_primeiro = None
    try:
        status, html, usada, n_links, achadas, pr = visitar(f["url"], "página cadastrada")
    except Exception as e:  # noqa
        erro_primeiro = e                     # a página cadastrada não abriu: o resgate abaixo tenta achar o endereço certo
        trilha.append({"passo": "página cadastrada", "url": f["url"], "status": 0, "links": 0, "candidatos": 0, "aceitos": 0,
                       "titulo": "", "amostra": [], "ms": 0, "erro": str(e).split("\n")[0][:100]})
        status, html, usada, n_links, achadas, pr = 0, "", f["url"], 0, [], {"candidatos": 0, "descartes": []}
    primeiro = {"status": status, "links": n_links}
    base_html, base_url = html, usada      # noqa
    aprendida = (MEM.get(f["nome"]) or {}).get("lista_url")
    if pr["candidatos"] == 0 and aprendida and aprendida.split("#")[0] not in visitadas:
        try:      # a lista de vagas que o robô achou numa rodada anterior: abre direto
            st2, h2, u2, nl2, ach2, pr2 = visitar(aprendida, "lista aprendida em rodada anterior")
            if 0 < st2 < 400 and pr2["candidatos"] > 0:
                status, html, usada, n_links, achadas, pr = st2, h2, u2, nl2, ach2, pr2
        except Exception:  # noqa
            pass
    resgate = None
    if pr["candidatos"] == 0 and RECEITAS.get(urlparse(usada).netloc):
        hr, okr = repetir_receitas(usada)         # chamada de rede aprendida em rodada anterior: repete direto, sem navegador
        if hr:
            nl_, ach_, p2_ = extrair(hr, usada)
            trilha.append({"passo": f"receita aprendida ({okr} chamada(s) de rede repetida(s))", "url": usada, "status": 200, "links": nl_,
                           "candidatos": p2_["candidatos"], "aceitos": len(ach_), "titulo": "", "amostra": amostra_links(hr, usada), "ms": 0})
            if p2_["candidatos"] > 0:
                status, html, n_links, achadas, pr = 200, hr, nl_, ach_, p2_
                resgate = "receita aprendida (chamada de rede)"
    if 0 < status < 400 and pr["candidatos"] == 0:
        # 1) links "Vagas / Oportunidades / Trabalhe conosco" da própria página, com até 2 saltos
        fila = [(u, 1) for u in links_de_lista(html, usada)[:3]]
        while fila and len(trilha) < 7:
            u, nivel_ = fila.pop(0)
            if u.split("#")[0] in visitadas:
                continue
            try:
                st2, h2, u2, nl2, ach2, pr2 = visitar(u, "seguiu link de vagas")
            except Exception:  # noqa
                continue
            if 0 < st2 < 400 and pr2["candidatos"] > 0:
                status, html, usada, n_links, achadas, pr = st2, h2, u2, nl2, ach2, pr2
                break
            if 0 < st2 < 400 and nivel_ < 2:
                fila += [(x, 2) for x in links_de_lista(h2, u2)[:2]]
    if pr["candidatos"] == 0 and 0 < status < 400 and not urlparse(f["url"]).path.strip("/"):
        # 2) caminhos comuns (/vagas, /oportunidades...), só com requisição simples
        raiz = urlparse(base_url)
        for c in CAMINHOS:
            u = f"{raiz.scheme}://{raiz.netloc}/{c}"
            if u in visitadas:
                continue
            try:
                rr = requests.get(u, headers={"User-Agent": UA}, timeout=10)
                if rr.status_code >= 400 or "html" not in rr.headers.get("content-type", "").lower():
                    continue
                visitadas.add(u)
                nl, ach, p2 = extrair(rr.text, rr.url)
                trilha.append({"passo": "tentou caminho comum", "url": rr.url, "status": rr.status_code, "links": nl,
                               "candidatos": p2["candidatos"], "aceitos": len(ach), "titulo": titulo_pagina(rr.text),
                               "amostra": amostra_links(rr.text, rr.url), "ms": 0})
                if p2["candidatos"] > 0:
                    status, html, usada, n_links, achadas, pr = rr.status_code, rr.text, rr.url, nl, ach, p2
                    break
            except Exception:  # noqa
                continue
    pular_resgate = False
    if pr["candidatos"] == 0 and not PROFUNDO:
        mm_ = MEM.get(f["nome"], {})
        try:
            dias_ = (dt.datetime.now(BRT).date() - dt.date.fromisoformat(mm_.get("resgate_em", "2000-01-01"))).days
        except Exception:  # noqa
            dias_ = 999
        if dias_ <= 3:
            pular_resgate = True     # a madrugada já tentou o resgate: de dia só confere o que já aprendeu (rodada mais leve)
    if pr["candidatos"] == 0 and not pular_resgate:
        r["resgate_feito"] = True
        for u_r, passo in resgate_urls(f, base_url, visitadas)[:(15 if PROFUNDO else 5)]:
            if u_r.split("#")[0] in visitadas:
                continue
            try:
                st2, h2, u2, nl2, ach2, pr2 = visitar(u_r, passo)
            except Exception:  # noqa
                continue
            if 0 < st2 < 400 and pr2["candidatos"] > 0:
                status, html, usada, n_links, achadas, pr = st2, h2, u2, nl2, ach2, pr2
                resgate = passo
                break
    lista_ok = usada if pr["candidatos"] > 0 else None
    # paginação da lista encontrada
    paginas, vistas_pag = 1, {usada}
    while paginas < 4 and achadas:
        prox = proxima_pagina(html, usada)
        if not prox or prox in vistas_pag:
            break
        try:
            st3, html3, _ = baixar(prox, browser)
        except Exception:  # noqa
            break
        if not 0 < st3 < 400:
            break
        vistas_pag.add(prox)
        n3, ach3, pr3 = extrair(html3, prox)
        trilha.append({"passo": f"página {paginas + 1} da lista", "url": prox, "status": st3, "links": n3,
                       "candidatos": pr3["candidatos"], "aceitos": len(ach3), "titulo": titulo_pagina(html3),
                       "amostra": amostra_links(html3, prox), "ms": 0})
        novos = [x for x in ach3 if x["url"] not in {y["url"] for y in achadas}]
        n_links += n3
        pr["candidatos"] += pr3["candidatos"]
        pr["descartes"] += pr3["descartes"][:20]
        paginas += 1
        if not novos:
            break
        achadas += novos
        html, usada = html3, prox
    chegou = any(t["candidatos"] > 0 for t in trilha)
    estado = ""
    try:
        import plataformas
        plat, _leitor = plataformas.detectar_plataforma(f["url"], base_html)
        if plat:
            r["plataforma"] = plat
            r["leitor"] = bool(_leitor)
        if not achadas and not chegou:
            for h_ in (html, base_html):
                estado = plataformas.estado_da_pagina(BeautifulSoup(h_ or "", "html.parser").get_text(" "))
                if estado:
                    break
        if estado == "vazia":
            chegou = True              # o próprio site disse “nenhum resultado”: a lista foi lida e está vazia (isto NÃO é falha)
    except Exception:  # noqa
        pass
    r["estado_pagina"] = estado
    r["trilha"] = trilha
    r["lista_url"] = lista_ok
    r["prof"] = {"links": sum(t["links"] for t in trilha), "candidatos": sum(t["candidatos"] for t in trilha),
                 "paginas": paginas, "aceitos": len(achadas), "visitadas": len(trilha), "chegou_lista": chegou}
    r["descartes_titulo"] = pr["descartes"][:60]
    r["detalhe"] = f"HTTP {primeiro['status']} · {len(trilha)} página(s) visitada(s) · lista: " + (usada[:70] if chegou else "não encontrada")
    if resgate:
        r["resgate"] = resgate
        r["detalhe"] += f" · {resgate}"
    if pular_resgate:
        r["detalhe"] += " · resgate já feito na madrugada (de dia só confere)"
    if erro_primeiro and not achadas:
        r["detalhe"] += " · erro: " + str(erro_primeiro).split("\n")[0][:80]
    if (primeiro["status"] >= 400 or primeiro["status"] == 0) and not achadas:
        r["status"] = "Falhou"
    elif achadas:
        r["status"] = "OK, com vagas compatíveis"
    elif chegou:
        r["status"] = "Carregou, sem vaga compatível hoje"
        if estado == "vazia":
            r["detalhe"] += " · o próprio site informa que não há vagas abertas agora"
    elif estado == "login":
        r["status"] = "Não lida (exige login ou bloqueia robôs)"
        r["detalhe"] = "O site pede login/cadastro para mostrar as vagas (confirmado pelo texto da página). " + r["detalhe"]
    elif primeiro["links"] < 5 and len(trilha) == 1:
        r["status"] = "Carregou sem lista de vagas (JavaScript ou login)"
    elif not urlparse(usada).path.strip("/") or len(trilha) > 1:
        r["status"] = "Não achou a lista de vagas (ficou na página inicial)"
    else:
        r["status"] = "Abriu a página, mas sem nenhuma vaga listada"
    return achadas


# Sites que de fato bloqueiam robôs (ou são spam): só entram por alerta de e-mail. Qualquer outra fonte marcada
# como "alerta" em fontes.json é TENTADA mesmo assim, com a escada de tentativas e o aprendizado de 5 dias.
SO_ALERTA_HOSTS = ("linkedin.com", "indeed.com", "glassdoor", "infojobs.com", "catho.com", "vagas.com.br")


# ---------------------------------------------------------------------------
# INVESTIGAÇÃO DE FONTES QUE NÃO ABREM (pedido do André, 03/12): antes de sugerir apagar qualquer fonte, o robô
# a investiga de verdade, de madrugada, em várias noites: testa o endereço e variações, confere se o domínio existe
# (registro.br / RDAP), se o site já existiu (Wayback) e pergunta a 3 buscadores (DuckDuckGo, Bing, Google).
# Cada teste conta como 1 tentativa. Só entra na lista “apagar” depois de INV_TENT_MIN tentativas em INV_NOITES_MIN
# madrugadas, sem nunca ter aberto e sem site achado. Nada é apagado sozinho: a decisão é do André.
# ---------------------------------------------------------------------------
INV_TENT_MIN = 60
INV_NOITES_MIN = 3
INV_ORCAMENTO_S = 100
LEDGER = {}                                       # memória carregada de dados/investigacao.json
TLDS = [".com.br", ".com", ".net", ".org.br", ".net.br", ".org"]
TOK_FRACOS = {"vagas", "vaga", "carreiras", "trabalhe", "conosco", "grupo", "group", "consultoria", "recursos", "humanos",
              "empresa", "oficial", "porto", "alegre"}


def _nome_limpo(nome):
    n = re.sub(r"\(.*?\)", " ", str(nome))
    n = re.sub(r"\s*[–-].*$", "", n)
    return " ".join(n.split())


def _slug_nome(nome):
    return re.sub(r"[^a-z0-9]", "", sem_acento_min(_nome_limpo(nome)))


def _tokens_nome(nome):
    return [t for t in re.findall(r"[a-z0-9]{3,}", sem_acento_min(_nome_limpo(nome))) if t not in TOK_FRACOS]


def _dominio_base(host):
    p = host.split(".")
    if len(p) >= 3 and ".".join(p[-2:]) in ("com.br", "org.br", "net.br"):
        return ".".join(p[-3:])
    return ".".join(p[-2:])


def _hosts_candidatos(f):
    """Endereços para testar: o cadastrado, com/sem www, outros finais (.com.br/.com/.net...) e o nome da empresa colado."""
    h = urlparse(f.get("url", "")).netloc.lower().split(":")[0]
    base = h[4:] if h.startswith("www.") else h
    out = []

    def add(x):
        if x and x not in out:
            out.append(x)
    add(base)
    add("www." + base if base else "")
    raiz = base
    for t in TLDS:
        if base.endswith(t):
            raiz = base[:-len(t)]
            break
    else:
        raiz = base.rsplit(".", 1)[0] if "." in base else base
    for t in TLDS[:3]:
        add(raiz + t if raiz else "")
        add("www." + raiz + t if raiz else "")
    slug = _slug_nome(f.get("nome", ""))
    if len(slug) >= 4 and slug != raiz:
        for t in (".com.br", ".com"):
            add(slug + t)
            add("www." + slug + t)
    return out[:12]


def _urls_bing(html):
    saida = []
    for m in re.finditer(r'<li class="b_algo".*?<a[^>]+href="([^"]+)"', html, re.S):
        u = html_mod.unescape(m.group(1))
        if "bing.com/ck/a" in u:
            mm = re.search(r"[?&]u=a1([A-Za-z0-9_\-]+)", u)
            if mm:
                try:
                    b = mm.group(1)
                    u = base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)).decode("utf-8", "ignore")
                except Exception:  # noqa
                    continue
        if u.startswith("http"):
            saida.append(u)
    return saida


def _resultados_busca(motor, consulta):
    """Devolve (ok, [endereços]) de um buscador. ok=False quando o buscador bloqueou ou não respondeu."""
    cab = {"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9"}
    try:
        if motor == "ddg":
            rr = requests.get("https://html.duckduckgo.com/html/", params={"q": consulta}, headers=cab, timeout=15)
            urls = [unquote(u) for u in re.findall(r"uddg=([^&\"']+)", rr.text)]
        elif motor == "bing":
            rr = requests.get("https://www.bing.com/search", params={"q": consulta, "setlang": "pt-BR"}, headers=cab, timeout=15)
            urls = _urls_bing(rr.text)
        else:
            rr = requests.get("https://www.google.com/search", params={"q": consulta, "hl": "pt-BR", "num": 10}, headers=cab, timeout=15)
            urls = [unquote(u) for u in re.findall(r"/url\?q=(https?://[^&\"]+)", rr.text)]
        if rr.status_code != 200:
            return False, []
        return bool(urls), [u for u in urls if u.startswith("http")]
    except Exception:  # noqa
        return False, []


def _site_plausivel(u):
    """Evita “site próprio” falso (Capta RH -> capta.org; Solução RH -> uma editora): a página precisa falar de RH/vagas em português."""
    h = urlparse(u).netloc.lower()
    try:
        import descoberta
        st, html, _f = descoberta._abrir(u, 8)
    except Exception:  # noqa
        return False
    t = sem_acento_min(re.sub(r"<[^>]+>", " ", html or "")[:40_000])
    rh = bool(re.search(r"recursos humanos|recrutamento|selecao de pessoal|selecao e recrutamento|curriculo|trabalhe conosco|vagas de emprego|banco de talentos|consultoria em rh", t))
    if st != 200 or not rh:
        return False
    return h.endswith(".br") or " porto alegre" in t or " rio grande do sul" in t


def investigar_fonte(f):
    """Uma bateria de testes sobre uma fonte que não abriu. Devolve o resumo desta madrugada (cada teste = 1 tentativa)."""
    t0 = time.time()
    T = []
    out = {"vivo": False, "bloqueia": False, "url_viva": None, "dns_ok": 0, "hosts": 0, "dominio": None, "wayback": None,
           "proprios": [], "agreg": 0, "orig_viva": False}

    def reg(tipo, alvo, ok, det=""):
        T.append({"t": tipo, "a": str(alvo)[:80], "ok": bool(ok), "d": str(det)[:60]})

    def tempo():
        return time.time() - t0 < INV_ORCAMENTO_S
    hosts = _hosts_candidatos(f)
    orig = hosts[0] if hosts else ""
    out["hosts"] = len(hosts)
    resolvem = []
    for h in hosts:
        if not tempo():
            break
        try:
            socket.getaddrinfo(h, 443)
            reg("dns", h, True, "existe")
            resolvem.append(h)
        except Exception:  # noqa
            reg("dns", h, False, "não existe")
    out["dns_ok"] = len(resolvem)
    live_h = None
    for h in resolvem[:4]:
        for modo in ("direto", "cabecalho"):
            if not tempo():
                break
            try:
                st, html, _ms = baixar_modo(f"https://{h}/", None, modo)
            except Exception as e:  # noqa
                reg("http", f"{h} ({modo})", False, tipo_erro(exc=e))
                continue
            if 0 < st < 400:
                reg("http", f"{h} ({modo})", True, f"HTTP {st}")
                live_h = live_h or h
                out["vivo"] = True
                if h == orig or h == "www." + orig:
                    out["orig_viva"] = True
                break
            if st in (401, 403, 429):
                reg("http", f"{h} ({modo})", True, f"HTTP {st} (bloqueia o robô, mas existe)")
                out["vivo"] = out["bloqueia"] = True
                break
            reg("http", f"{h} ({modo})", False, tipo_erro(status=st))
    if live_h:
        for c in CAMINHOS:
            if not tempo():
                break
            u = f"https://{live_h}/{c}"
            try:
                st, html, _ms = baixar_modo(u, None, "cabecalho")
                ok = 0 < st < 400 and len(html) >= 600
                reg("caminho", u, ok, f"HTTP {st}")
                if ok and not out["url_viva"]:
                    out["url_viva"] = u
            except Exception as e:  # noqa
                reg("caminho", u, False, tipo_erro(exc=e))
        if not out["url_viva"]:
            out["url_viva"] = f"https://{live_h}/"
        if urlparse(f.get("url", "")).netloc.lower().replace("www.", "") == live_h.replace("www.", "") and out["url_viva"].rstrip("/") == f.get("url", "").rstrip("/"):
            out["url_viva"] = None
    if orig and tempo():
        dom = _dominio_base(orig)
        try:
            u = f"https://rdap.registro.br/domain/{dom}" if dom.endswith(".br") else f"https://rdap.org/domain/{dom}"
            rr = requests.get(u, headers={"User-Agent": UA}, timeout=12)
            if rr.status_code == 200:
                out["dominio"] = "registrado"
            elif rr.status_code == 404:
                out["dominio"] = "livre"
            reg("dominio", dom, rr.status_code in (200, 404), {200: "registrado", 404: "NÃO registrado"}.get(rr.status_code, f"HTTP {rr.status_code}"))
        except Exception as e:  # noqa
            reg("dominio", dom, False, tipo_erro(exc=e))
    if orig and tempo():
        try:
            jj = requests.get("https://archive.org/wayback/available", params={"url": orig}, timeout=15).json()
            snap = bool((jj.get("archived_snapshots") or {}).get("closest"))
            out["wayback"] = snap
            reg("wayback", orig, True, "já existiu (há cópia antiga)" if snap else "sem cópia antiga")
        except Exception as e:  # noqa
            reg("wayback", orig, False, tipo_erro(exc=e))
    if not out["vivo"]:
        nome = _nome_limpo(f.get("nome", ""))
        toks = _tokens_nome(f.get("nome", "")) + [t for t in re.findall(r"[a-z0-9]{4,}", (orig or "").split(".")[0]) if t not in TOK_FRACOS]
        consultas = [("ddg", f"{nome} vagas"), ("ddg", f"{nome} trabalhe conosco"), ("ddg", f"{nome} Porto Alegre RH"),
                     ("ddg", f'"{nome}" site oficial'), ("ddg", f"{nome} {orig}" if orig else f"{nome} empresa"),
                     ("bing", f"{nome} vagas Porto Alegre"), ("bing", f"{nome} trabalhe conosco"), ("bing", f"{nome} {orig}" if orig else f"{nome} site"),
                     ("google", f"{nome} vagas Porto Alegre"), ("google", f"{nome} trabalhe conosco"),
                     ("ddg", f"{nome} Porto Alegre"), ("ddg", f"{nome} empresa CNPJ"), ("bing", f"{nome} Porto Alegre RH"),
                     ("bing", f'"{nome}" site oficial'), ("google", f'"{nome}" site oficial'), ("google", f"{nome} {orig}" if orig else f"{nome} RH")]
        vistos = set()
        for motor, q in consultas:
            if not tempo():
                break
            ok, urls = _resultados_busca(motor, q)
            hit_p, hit_a = 0, 0
            for u in urls:
                h = urlparse(u).netloc.lower().replace("www.", "")
                chave = sem_acento_min(u)
                if not toks or not any(t in chave for t in toks):
                    continue
                if any(x in h for x in HOSTS_NAO) or "ohub.com" in h:
                    hit_a += 1
                elif any(t in h for t in toks) and u not in vistos and _site_plausivel(u):
                    vistos.add(u)
                    hit_p += 1
                    out["proprios"].append(u)
            out["agreg"] += hit_a
            reg(f"busca-{motor}", q, ok, f"{hit_p} site(s) próprio(s), {hit_a} em agregadores" if ok else "buscador bloqueou/sem resposta")
    out["proprios"] = out["proprios"][:5]
    out["n"] = len(T)
    out["tent"] = T[:60]
    out["segundos"] = int(time.time() - t0)
    return out


def investigar_e_tentar(f, browser, hist_fontes, r, achadas):
    """Madrugada: fonte que ainda falhou depois das tentativas extras. Investiga e, se achar um endereço vivo diferente, tenta ele."""
    try:
        inv = investigar_fonte(f)
    except Exception as e:  # noqa
        r["detalhe"] = (r.get("detalhe") or "") + f" · investigação falhou: {str(e)[:50]}"
        return r, achadas
    r["invest"] = inv
    alt = inv.get("url_viva")
    if alt and alt != f.get("url"):
        try:
            r3, ach3 = processar_fonte(dict(f, url=alt), browser, hist_fontes)
        except Exception:  # noqa
            return r, achadas
        if ach3 or r3.get("status") != "Falhou":
            r3["invest"] = inv
            r3["url_alternativa"] = alt
            r3["detalhe"] = (r3.get("detalhe") or "") + f" · madrugada: o endereço cadastrado não abre, mas {alt[:70]} abre (use este)"
            return r3, ach3
    return r, achadas


def cacar_lista(f, browser, hist_fontes, r, achadas):
    """Madrugada: a página abre mas não mostra lista de vagas. O agente procura onde ficam (caminhos, subdomínios, sistemas de recrutamento)."""
    try:
        import agente
        h = agente.cacar(f, plataformas_det(), nivel)
    except Exception as e:  # noqa
        r["detalhe"] = (r.get("detalhe") or "") + f" · caça à lista falhou: {str(e)[:50]}"
        return r, achadas
    r["caca"] = {"tent": h["tent"], "banco": h["banco"], "email_rh": h["email_rh"], "ats": h["ats"], "segundos": h["segundos"],
                 "achou": [{"url": a["url"], "plataforma": a["plataforma"], "como": a.get("como", ""), "cargos": a.get("cargos_exemplo", [])} for a in h["achou"]]}
    for alt in h["achou"]:
        try:
            r3, ach3 = processar_fonte(dict(f, url=alt["url"]), browser, hist_fontes)
        except Exception:  # noqa
            continue
        if ach3 or r3.get("status", "").startswith(("OK", "Carregou, sem vaga", "Carregou, vagas")):
            r3["caca"] = r["caca"]
            r3["url_alternativa"] = alt["url"]
            r3["detalhe"] = (r3.get("detalhe") or "") + f" · madrugada: achei onde ficam as vagas ({alt.get('como', '')}): {alt['url'][:70]} (use este endereço)"
            return r3, ach3
    if h["achou"]:
        r["url_alternativa"] = h["achou"][0]["url"]
    r["detalhe"] = (r.get("detalhe") or "") + f" · madrugada: {h['tent']} endereços testados"
    return r, achadas


def atualizar_ledger(L, resultado, dia):
    """Soma as tentativas desta madrugada ao livro-razão (dados/investigacao.json)."""
    d_br = f"{dia[8:10]}/{dia[5:7]}"
    for r in resultado:
        nome = r["nome"]
        inv = r.get("invest")
        if not inv:
            if nome in L and r.get("status") and r["status"] != "Falhou" and not r["status"].startswith(("Não rodou", "Pausada", "Não lida", "Sem link")):
                L[nome]["viva"] = True        # abriu depois: nunca mais é candidata a apagar
                L[nome]["viva_em"] = dia
            continue
        m = L.setdefault(nome, {"primeira": dia, "noites": [], "tentativas": 0, "viva": False, "bloqueia": False, "dns_ok": 0,
                                "dominio": None, "wayback": None, "agreg": 0, "proprios": [], "provas": [], "url": r.get("url", "")})
        m["url"] = r.get("url", "") or m.get("url", "")
        if m.get("v") != 2:      # 08/12: sites achados antes do filtro rígido (capta.org, cursor.com...) eram falsos: recomeça só essa lista
            m["proprios"] = []
            m["v"] = 2
        if dia not in m["noites"]:
            m["noites"] = (m["noites"] + [dia])[-30:]
        m["tentativas"] += inv.get("n", 0)
        m["ultima"] = dia
        m["dns_ok"] = max(m["dns_ok"], inv.get("dns_ok", 0))
        m["agreg"] += inv.get("agreg", 0)
        if inv.get("vivo"):
            m["viva"] = True
        if inv.get("bloqueia"):
            m["bloqueia"] = True
        if inv.get("dominio"):
            m["dominio"] = inv["dominio"]
        if inv.get("wayback") is not None:
            m["wayback"] = inv["wayback"] or m.get("wayback") or False
        for u in inv.get("proprios", []):
            if u not in m["proprios"]:
                m["proprios"] = (m["proprios"] + [u])[-5:]
        if inv.get("url_viva"):
            m["url_viva"] = inv["url_viva"]
        busca_ok = sum(1 for x in inv.get("tent", []) if x["t"].startswith("busca") and x["ok"])
        m["provas"] = (m["provas"] + [f"{d_br}: {inv.get('n', 0)} tentativas · endereços que existem {inv.get('dns_ok', 0)}/{inv.get('hosts', 0)} · "
                                       f"domínio {inv.get('dominio') or 'sem resposta'} · cópia antiga {'sim' if inv.get('wayback') else 'não'} · "
                                       f"{busca_ok} buscas responderam, {len(inv.get('proprios', []))} site(s) próprio(s), {inv.get('agreg', 0)} em agregadores"])[-6:]
    return L


def veredito_inv(m):
    n, nn = m["tentativas"], len(m["noites"])
    if m.get("viva") and not m.get("bloqueia"):
        return "viva", "Já abriu: não apagar"
    if m.get("bloqueia"):
        return "bloqueada", "O site existe mas bloqueia o robô: manter descansando e cobrir por alerta de e-mail ou API"
    if n < INV_TENT_MIN or nn < INV_NOITES_MIN:
        return "investigando", f"Investigando: {min(n, INV_TENT_MIN)}/{INV_TENT_MIN} tentativas · {min(nn, INV_NOITES_MIN)}/{INV_NOITES_MIN} madrugadas"
    if m.get("proprios"):
        return "trocar", "O endereço cadastrado está morto, mas achei site próprio na web: troque o endereço"
    if m.get("agreg", 0) > 0:
        return "apagar", "Sem site próprio: a empresa só aparece em agregadores (que já cobrimos): sugiro apagar a fonte"
    return "apagar", "Sem site, sem presença na web e sem vagas: sugiro apagar"


def resumo_ledger(L, resultado):
    nomes = {r["nome"]: r for r in resultado}
    lista, cont = [], {"investigando": 0, "apagar": 0, "trocar": 0, "bloqueada": 0, "viva": 0}
    for nome, m in L.items():
        if nome not in nomes:
            continue                    # fonte já removida do fontes.json
        cat, txt = veredito_inv(m)
        cont[cat] += 1
        lista.append({"nome": nome, "url": m.get("url", ""), "cat": cat, "veredito": txt, "tentativas": m["tentativas"],
                      "noites": len(m["noites"]), "dominio": m.get("dominio"), "wayback": m.get("wayback"), "dns_ok": m.get("dns_ok", 0),
                      "agreg": m.get("agreg", 0), "proprios": m.get("proprios", [])[:3], "provas": m.get("provas", [])[-4:],
                      "primeira": m.get("primeira"), "ultima": m.get("ultima")})
    ordem = {"apagar": 0, "trocar": 1, "investigando": 2, "bloqueada": 3, "viva": 4}
    lista.sort(key=lambda x: (ordem[x["cat"]], -x["tentativas"], x["nome"]))
    return {"resumo": cont, "lista": lista, "tent_min": INV_TENT_MIN, "noites_min": INV_NOITES_MIN}


def tentar_mesmo_assim(f):
    u = (f.get("url") or "").lower()
    if not u or f.get("grupo") == "Alerta por e-mail":
        return False
    return not any(h in u for h in SO_ALERTA_HOSTS)


def processar_fonte(f, browser, hist_fontes=None):
    """Abre uma fonte e devolve (resultado da fonte, vagas candidatas)."""
    if f["tipo"] == "alerta" and tentar_mesmo_assim(f):
        f = dict(f, tipo="pagina")       # antes ficava só em “alerta” sem nunca ser aberto; agora é tentado e aprende
    r = {"nome": f["nome"], "url": f.get("url", ""), "tipo": f["tipo"], "grupo": f.get("grupo", ""),
         "status": "", "detalhe": ""}
    if f.get("editada"):
        r["editada"] = True
    achadas = []
    CTX.update({"nome": f["nome"], "eventos": [], "melhor": None, "modos_ok": None})
    pz = pausada(f, hist_fontes or {}, dt.datetime.now(BRT).date())
    if pz and pz[1] is not None:
        r["status"] = "Pausada: falhou 3 rodadas seguidas"
        r["detalhe"] = f"Última tentativa em {pz[0]}. Testa de novo em {pz[1]} dia(s)."
        r["pausada"] = True
        return r, achadas
    try:
        via_api = None
        if re.search(r"\.selecty\.com\.br", f.get("url", "")) and f["tipo"] in ("alerta", "pagina"):
            import plataformas        # portal Selecty: o site precisa de JavaScript, mas a lista vem de uma API pública
            tot, achadas, erro = plataformas.selecty_fonte(f["url"], {"nivel": nivel, "detectar_local": detectar_local})
            if not erro:
                via_api = tot
                r["status"] = "OK, com vagas compatíveis" if achadas else "Carregou, sem vaga compatível hoje"
                r["detalhe"] = f"{tot} vagas lidas direto da API do portal Selecty; {len(achadas)} compatível(is) com o seu perfil"
                r["prof"] = {"links": tot, "candidatos": tot, "paginas": 1, "aceitos": len(achadas), "visitadas": 1, "chegou_lista": True}
                r["trilha"] = [{"passo": "API Selecty (/backend/vacancy)", "url": f["url"], "status": 200, "links": tot, "candidatos": tot,
                                "aceitos": len(achadas), "titulo": "", "amostra": [a["titulo"] for a in achadas[:3]], "ms": 0}]
        elif re.search(r"vipdh\.com\.br", f.get("url", "")) and f["tipo"] in ("alerta", "pagina"):
            tot, achadas, erro = vipdh_fonte({"nivel": nivel, "detectar_local": detectar_local})
            if not erro or tot:
                via_api = tot
                r["status"] = "OK, com vagas compatíveis" if achadas else "Carregou, sem vaga compatível hoje"
                r["detalhe"] = f"{tot} vagas lidas no painel da VIP DH (blocos de texto, várias páginas); {len(achadas)} compatível(is) com o seu perfil"
                r["prof"] = {"links": tot, "candidatos": tot, "paginas": 1, "aceitos": len(achadas), "visitadas": 1, "chegou_lista": True}
                r["trilha"] = [{"passo": "Painel de vagas VIP DH", "url": VIPDH_BASE, "status": 200, "links": tot, "candidatos": tot,
                                "aceitos": len(achadas), "titulo": "", "amostra": [a["titulo"] for a in achadas[:3]], "ms": 0}]
        elif re.search(r"portaldetalentos\.senior\.com\.br", f.get("url", "")) and f["tipo"] in ("alerta", "pagina"):
            import plataformas        # Portal de Talentos Senior: lista pública por API (3 mil vagas de todas as empresas do sistema)
            tot, achadas, erro = plataformas.senior_buscar({"nivel": nivel, "detectar_local": detectar_local})
            if not erro:
                via_api = tot
                r["status"] = "OK, com vagas compatíveis" if achadas else "Carregou, sem vaga compatível hoje"
                r["detalhe"] = f"{tot} vagas lidas direto da API do Portal de Talentos Senior (todas as empresas); {len(achadas)} do RS/remoto compatível(is)"
                r["prof"] = {"links": tot, "candidatos": tot, "paginas": 1, "aceitos": len(achadas), "visitadas": 1, "chegou_lista": True}
                r["trilha"] = [{"passo": "API Senior (searchVacancies)", "url": f["url"], "status": 200, "links": tot, "candidatos": tot,
                                "aceitos": len(achadas), "titulo": "", "amostra": [a["titulo"] for a in achadas[:3]], "ms": 0}]
        if via_api is not None:
            r["plataforma"] = "selecty" if "selecty" in f.get("url", "") else ("vipdh" if "vipdh" in f.get("url", "") else "senior_talentos")
        elif f["tipo"] == "alerta" and not tentar_mesmo_assim(f):
            r["status"] = "Não lida (exige login ou bloqueia robôs)"
            r["detalhe"] = f.get("nota") or "Use alerta por e-mail nesse site"
        elif f["tipo"] == "gupy":
            n, achadas, erro, info = gupy()
            r["status"] = "Falhou" if erro and not n else ("OK, com vagas compatíveis" if n else "Carregou, sem vaga compatível hoje")
            r["detalhe"] = erro or f"{n} vagas via {info}"
        elif f["tipo"] == "agregadores":
            import agregadores        # APIs oficiais (Adzuna, Jooble, Careerjet): só rodam com a chave cadastrada nos segredos do GitHub
            tot, achadas, erro, info, est = agregadores.buscar({"nivel": nivel, "detectar_local": detectar_local})
            r["api_estado"] = est
            if not est:
                r["status"] = "Não rodou: falta cadastrar a chave da API"
                r["detalhe"] = "Cadastre ADZUNA_APP_ID/ADZUNA_APP_KEY, JOOBLE_KEY ou CAREERJET_KEY em Settings > Secrets > Actions (e no vagas.yml)"
            else:
                r["status"] = "Falhou" if erro else ("OK, com vagas compatíveis" if achadas else "Carregou, sem vaga compatível hoje")
                r["detalhe"] = erro or f"{tot} vagas lidas pelas APIs oficiais ({info}); {len(achadas)} compatível(is) do RS/remoto"
                r["plataforma"] = "api_agregadores"
                r["leitor"] = True
        elif f["tipo"] == "busca_aberta":
            import busca_aberta        # procura vagas no DuckDuckGo/Bing/Google por cargo e competência, sem lista de sites
            def _abrir_ba(u):
                import descoberta
                return descoberta._abrir(u, 9)
            tot, achadas, erro, info, resumo = busca_aberta.buscar(
                {"nivel": nivel, "detectar_local": detectar_local, "resultados_busca": _resultados_busca, "abrir": _abrir_ba,
                 "info_estruturada": info_estruturada, "encerrada": ENCERRADA_RE, "hosts_nao": HOSTS_NAO, "spam": spam_dominios(),
                 "hosts_conhecidos": [urlparse(x).netloc.lower() for x in TODAS_URLS if x],
                 "empresas_portais": empresas_de_portais()},
                PERFIL, RAIZ / "dados" / "busca_aberta.json", profundo=PROFUNDO, hoje=hoje_brt().isoformat())
            r["busca_aberta"] = resumo       # inclui resumo["estado"]: o montar() grava em dados/busca_aberta.json (cada lote roda numa máquina separada)
            r["status"] = "Falhou" if erro else ("OK, com vagas compatíveis" if achadas else "Carregou, sem vaga compatível hoje")
            r["detalhe"] = erro or info
            r["plataforma"] = "busca_aberta"
            r["leitor"] = True
        elif f["tipo"] == "coletor_local":
            import coletor_local       # vagas lidas no navegador do PC do André (sites que bloqueiam o GitHub); ver coletor_local.py
            tot, achadas, erro, info, resumo_cl = coletor_local.buscar(
                {"nivel": nivel, "detectar_local": detectar_local, "encerrada": ENCERRADA_RE},
                RAIZ / "dados" / "coletor_local.json", hoje_brt().isoformat())
            r["coletor_local"] = resumo_cl
            r["status"] = "Falhou" if erro else ("OK, com vagas compatíveis" if achadas else "Carregou, sem vaga compatível hoje")
            r["detalhe"] = erro or info
            r["plataforma"] = "coletor_local"
            r["leitor"] = True
        elif f["tipo"] == "plataformas":
            import plataformas
            urls = list(TODAS_URLS)
            n, achadas, erro, info = plataformas.buscar({"nivel": nivel, "detectar_local": detectar_local,
                                                          "vagas_do_json": vagas_do_json}, urls)
            r["status"] = "Falhou" if erro and not n else ("OK, com vagas compatíveis" if n else "Carregou, sem vaga compatível hoje")
            r["detalhe"] = erro or info
        elif not f.get("url"):
            r["status"] = "Sem link cadastrado"
            r["detalhe"] = "Preencha o campo url em fontes.json"
        else:
            achadas = explorar(f, browser, r)
    except Exception as e:  # noqa
        r["status"] = "Falhou"
        r["detalhe"] = str(e).split("\n")[0][:120]
        r.setdefault("trilha", [{"passo": "página cadastrada", "url": f.get("url", ""), "status": 0, "links": 0, "candidatos": 0,
                                 "aceitos": 0, "titulo": "", "amostra": [], "ms": 0, "erro": r["detalhe"]}])
        r.setdefault("prof", {"links": 0, "candidatos": 0, "paginas": 0, "aceitos": 0, "visitadas": 1, "chegou_lista": False})
    r["obs"] = {"eventos": list(CTX["eventos"]), "melhor": CTX["melhor"], "modos_ok": CTX.get("modos_ok")}
    for v in achadas:
        v["fonte"], v["grupo"] = f["nome"], f.get("grupo", "")
    return r, achadas


def separar_fora(vagas, fora):
    for u, v in list(vagas.items()):
        if v.get("regiao") == "fora":
            fora.append({"titulo": v["titulo"], "motivo": "Fora do RS: " + v.get("local", ""), "fonte": v["fonte"], "url": u})
            del vagas[u]


def coletar(fontes, indices):
    """Roda um lote de fontes (os índices dados), abre o link de cada vaga e já filtra, pontua e audita."""
    TODAS_URLS[:] = [x["url"] for x in fontes if isinstance(x, dict) and x.get("tipo") == "pagina" and x.get("url", "").startswith("http")]
    resultado, vagas = [], {}
    t_lote = time.time()
    orc_fontes = (125 if PROFUNDO else 38) * 60      # o GitHub corta o lote em 170 min (madrugada) / 60 min (dia): paramos antes, guardando o que já foi lido
    orc_total = (145 if PROFUNDO else 50) * 60
    hp = RAIZ / "dados" / "historico.json"
    hist_fontes = json.loads(hp.read_text("utf-8")).get("fontes", {}) if hp.exists() else {}
    fora, fb = [], {"n": 0, "max": 40}
    ap = RAIZ / "dados" / "aprendizado.json"
    try:
        MEM.update(json.loads(ap.read_text("utf-8")) if ap.exists() else {})
    except Exception:  # noqa
        pass
    try:
        lg = RAIZ / "dados" / "investigacao.json"
        LEDGER.update(json.loads(lg.read_text("utf-8")) if lg.exists() else {})
    except Exception:  # noqa
        pass
    try:
        rp = RAIZ / "dados" / "receitas.json"
        RECEITAS.update(json.loads(rp.read_text("utf-8")) if rp.exists() else {})
    except Exception:  # noqa
        pass
    with (sync_playwright() if sync_playwright else nullcontext()) as pw:
        browser = None
        if pw:
            try:
                browser = pw.chromium.launch()
            except Exception as e:  # noqa
                print("Navegador indisponível:", str(e)[:80])
        for i in indices:
            rit = ritmo_fonte(fontes[i], hist_fontes.get(fontes[i].get("nome"), {}))
            RITMO_RESUMO[rit] += 1
            if time.time() - t_lote > orc_fontes:
                RITMO_RESUMO["puladas"] += 1
                resultado.append({"nome": fontes[i]["nome"], "url": fontes[i].get("url", ""), "tipo": fontes[i]["tipo"],
                                  "grupo": fontes[i].get("grupo", ""), "status": "Não rodou (tempo do lote esgotado)",
                                  "detalhe": "O lote levou o tempo máximo e esta fonte ficou para a próxima rodada (o resto do lote foi guardado normalmente).",
                                  "vagas": 0, "ritmo": rit, "ordem": i})
                continue
            if descansar_agora(rit):
                RITMO_RESUMO["puladas"] += 1
                resultado.append({"nome": fontes[i]["nome"], "url": fontes[i].get("url", ""), "tipo": fontes[i]["tipo"],
                                  "grupo": fontes[i].get("grupo", ""), "status": "Não rodou (ritmo): descansa de dia",
                                  "detalhe": ("Fonte fria: não trouxe vaga compatível nas últimas rodadas; roda só na madrugada."
                                              if rit == "fria" else "Fonte morna: traz poucas vagas; roda só na rodada do meio-dia e na madrugada."),
                                  "vagas": 0, "ritmo": rit, "ordem": i})
                continue
            r, achadas = processar_fonte(fontes[i], browser, hist_fontes)
            r["ritmo"] = rit
            if PROFUNDO and (r.get("status") == "Falhou" or not achadas):
                # madrugada: tenta de novo as fontes que falharam ou vieram vazias (até 2 vezes, com pausa)
                for tent in (1, 2):
                    time.sleep(20 * tent)
                    try:
                        r2, ach2 = processar_fonte(fontes[i], browser, hist_fontes)
                    except Exception:  # noqa
                        continue
                    if ach2 or r2.get("status") != "Falhou":
                        r, achadas = r2, ach2
                        r["detalhe"] = (r.get("detalhe") or "") + f" · madrugada: deu certo na tentativa extra {tent}"
                        break
                else:
                    r["detalhe"] = (r.get("detalhe") or "") + " · madrugada: 2 tentativas extras sem sucesso"
            if PROFUNDO and r.get("status") == "Falhou" and not achadas and fontes[i].get("tipo") in ("pagina", "alerta") and fontes[i].get("url"):
                r, achadas = investigar_e_tentar(fontes[i], browser, hist_fontes, r, achadas)
            if PROFUNDO and not achadas and fontes[i].get("tipo") in ("pagina", "alerta") and fontes[i].get("url") and fontes[i].get("grupo") != "Agregador" and \
                    r.get("status", "").startswith(("Não achou a lista", "Carregou sem lista", "Abriu a página, mas sem")) and r.get("estado_pagina") != "vazia":
                r, achadas = cacar_lista(fontes[i], browser, hist_fontes, r, achadas)
            r["ordem"] = i
            for v in achadas:
                v["ordem"] = i
                vagas.setdefault(v["url"], v)
            resultado.append(r)
        separar_fora(vagas, fora)
        for v in list(vagas.values())[:250]:
            if time.time() - t_lote > orc_total:
                break
            if "verificada" not in v and any(h in urlparse(v["url"]).netloc.lower() for h in HOSTS_NAO_TESTAR):
                v["verificada"], v["descricao"], v["link_status"] = False, v.get("descricao", ""), "nao_testado"
                continue
            if "verificada" not in v:
                v["verificada"], v["descricao"], info, final = verificar(v["url"], browser, fb)
                aplicar_info(v, info)
                auditar_link(v, final, info, v["descricao"])
        if browser:
            browser.close()
    separar_fora(vagas, fora)          # o dado estruturado pode revelar que a vaga é de fora do RS
    for v in vagas.values():
        if "link_status" not in v:       # Gupy vem da API oficial; o resto acima de 250 não foi testado
            v["link_status"] = "ok" if v.get("verificada") else "nao_testado"
        avaliar(v)
    fora += [{"titulo": v["titulo"], "motivo": v["descartar"], "fonte": v["fonte"], "url": v["url"]}
             for v in vagas.values() if v.get("descartar")]
    vagas = {u: v for u, v in vagas.items() if not v.get("descartar")}
    for r in resultado:
        r["vagas"] = sum(1 for v in vagas.values() if v["fonte"] == r["nome"])
        if r["status"].startswith("OK") and r["vagas"] == 0:
            meus = [x for x in fora if x["fonte"] == r["nome"]]
            if not meus:
                r["status"] = "Carregou, vagas já listadas por outra fonte"
            elif all(x["motivo"].startswith("Fora do RS") for x in meus):
                r["status"] = "Carregou, só vagas fora do RS"
            else:
                r["status"] = "Carregou, vagas descartadas pelos filtros"
    for v in vagas.values():
        v["descricao"] = v.get("descricao", "")[:2500]
    return resultado, list(vagas.values()), fora


def escrever_aviso(novas, total, carimbo):
    """Cria o texto do aviso (o GitHub transforma em e-mail) com as vagas Alta novas; sem novas, apaga."""
    arq, tit = RAIZ / "aviso.md", RAIZ / "aviso-titulo.txt"
    if not novas:
        for a in (arq, tit):
            a.unlink(missing_ok=True)
        return
    repo = os.environ.get("GITHUB_REPOSITORY", "andrececcon-droid/vagas")
    painel = f"https://{repo.split('/')[0]}.github.io/{repo.split('/')[1]}/"
    linhas = []
    for i, v in enumerate(novas, 1):
        quem = " · ".join(x for x in (v.get("empresa") or v["fonte"], v.get("local", "")) if x)
        comp = ", ".join(v.get("comp", [])[:4])
        linhas.append(f"{i}. **{v['titulo']}** · {quem}\n   {v.get('porque', '')}" + (f"\n   Suas competências: {comp}" if comp else "")
                      + f"\n   [Abrir a vaga]({v['url']}) · fonte: {v['fonte']}")
    resto = f"\n\n…e mais {total - len(novas)} no painel." if total > len(novas) else ""
    arq.write_text("\n\n".join(linhas) + resto + f"\n\n[Abrir o painel]({painel})\n", "utf-8")
    tit.write_text(f"🔔 {total} vaga(s) nova(s) compatível(is) — {carimbo}", "utf-8")


ICONE_192 = "iVBORw0KGgoAAAANSUhEUgAAAMAAAADACAIAAADdvvtQAAADkklEQVR42u3cwXUTQRBFUcxxCiYVlqwJgqUJii1BsLWXpEIUBGAOoBl1T9Wv+5Y+tjTTev1/ydLMw9PzyzvgKO8tAQgEAoFAIBBAIBAIBAKBAAKBQCAQCAQQCAQCgUAggEAgEAgEAoFAAIFAIBAIBAIIBAKBQCAQQCAQCAQCgQACgUAgEAgEAgEEAoFAIBAIIBA28bjzyX59+7TuwT98fe219BmrIYHQR6Cl22LphhY/EggRAgmhsFlQAqGbQO3eLjVi/9qmJVD9Fus17KswJAqkxWJWNTCBKndEWH9dKZAQyljPzBmo5kbPi5+LBRJCASvpXRgI1KEvIvvreoG0WPc1TK6wOps+NX5KCCSEWq+eIRr9BVq3jSp0x7pjqBDeEggEAoFSWyy7vyQQggTKC6H4+JFAyBLIPxXbrdKUBNrfYsEfX6gw5AqUMUpPGJ8lEEIFMko3WplZCbSnxYaMz6UFEkJd1sQMBAJV6pdR/VVaIC3WYjUmVti6kJgWP9UFEkL118EQjWiBFm2+FV2zqL+Kx7AEAoEKBMbA8bmNQJNH6frnrsIwQKDio/TM8VkCYZJA0yahLuc7PYHOt8/Y918EwjCBCo7Sk8dnCYR5Ak0YpXudowQ63kTDx+euAmWHULuzk0AH40T8EAhTBUptsY7nJYGOtJL+ai9QXgg1PSMJhKkCrdiy/9NNK/qrb6BKIBBoYwgZn6MEyhilW5+FBMJsgXaO0sZnCQQCXRRC4kcCgUAgUMcW018SCAQK2tAx3yaQQP9uMR9fTBGoy7ZO+jKTBLphlMZbHi1BOz5++fH2hz+/f77kYB6enl9kRov++qM3l5skgbpGzt9/eZtGgTNQ5RH1wLHdZM/JvyLQ6Oy5xKFMgWqG0K1Hdd6ADQ5JoMDs2ekQgZLt2eBQrEDVWiz1en4JFB4/q0MoWaA6mz74plgSCASqvfVvOoZ1XbPokSUQCAQCpbZY/I2tJRAIVDUGJtxXXwKBQCXD4Ngzrvsi2KJHlkAgEAgU1mJnnmtF16xrRgkEAhULofPPct/AWHqFhgQqyr1e9dXX94wTaHUI3fHxz7/2G64Ok0CxObTn2sLAS5vzOPBVnm1XphIoTaPN18YTKMQkd+dASwzRIBAIBAKBQACBQCAQCAQCCAQCgUAgEEAgEAgEAoEAAoFAIBAIBAIBBAKBQCAQCCAQCAQCgUAAgUAgEAgEAggEAoFAaM9vfbEgtrZOKiYAAAAASUVORK5CYII="
ICONE_512 = "iVBORw0KGgoAAAANSUhEUgAAAgAAAAIACAIAAAB7GkOtAAAJwUlEQVR42u3cvXUbaRKGUUCHKUCp0JTNIGhCQcllEHRBk6koChlwdCg0jrrRQH9V77327s6g/576ana0PxxPOwDyfHMJAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAQAAAyPLkElz3+9ePtJ/8/eeH++559jw7AQAgAKkCx4fAIdGd9f4KAAACgEMA7qk3VwAAEACHAMA7KwB0ZwvkbiIAAAiAEyXgbRUAEtgbuI8IAMYK8J4KAIZH3EEEwHABeEMFAAABoB07BPcOAcAZE7ybAgCAABg0EtgkuGveSgEAQAAcAhwCcL+8jwIAgAAAIABOne3YArlT3kQBAEAAHAIcAnCPvIMCAIAAOAQA3j4BoB1bIHcHAQBAAJxDnUPBeycAJLBncF8QAAwj4I0TAAybuCMIgJEE8K4JAAACQDt2Du4FAoCTKXjLBAAAATCeJLB5cBe8XwIAgADgEIDr780SAAAEAAABcFZtxxbIlfdOCQAAAoBDAK65t0kAABAAhwDAeyQAtGML5GojAAAIAE6v4A0SABLYS7jOCABGGPDuCACGU1xhBMAgA3hrBAAAAaAdOwrXFgHAeRa8LwIAgAAYahLYVLiq3hQBAEAAcAjA9fSOCAAAAgCAAMSwBcKV9HYIAAAC4BBgdMX4b/wXAAAEwLAD3ggEgLJsgVw9BAAAAcCZF7wLAkACewzXDQHA4APeAgHAMIsrhgAYf1wEPP8IAAACQDt2Gq4VAoBTMHjyBQAAATAKJfxMmw1XyfgvAAAIAA4BGP8RAAAEAAABSGILFM7+BwEAQAAcAoy6xn9POAIAgAAYkcCzjQBQli2Qq4EAACAAOCnjqUYASGDv4TogABiX8DwjABh+XQEQAAxNeJIRAAAEgHaSdyD2PwgAzs54hhEAAASAnAEqcxOS8KuN/wIAgABgjHIIMP4jAAAIAAACQPBpOmcLZP+DAAAgABipYkZj4z8CAIAAYLDCU4oAQO8NiT/9DQEAQABwvsbziQDAWdc9if0PAoAhC08mAgAxw7LxHwHAqIVnEgEAQADgX512JvY/CABO3HgaEQAABABj15Qem5P2+x/jvwAAIAAYvozPxn8EAAABAEAAcAafo+4Wxf4HAQBAADCIxYzSxn8EAAABwDiG5w0BgLlqbVT86W8IAAACgFM5njQEAJapslex/0EAMJrhGUMAIGa4Nv4jABjQ8HQhAAAIANxu5B2L/Q8CgHM6nisEAAABwLC2ljE3Lb33P8Z/AQBAADCyGbeN/wgAAAIAgADg5H5n42xd7H8QAAAEAONbzOht/EcAABAADHF4chAAuLdtNzD+9DcEAAABwFkezwwCAI+x1R7G/gcBwECHpwUBgJhDgPEfAcBYh+cEAQBAAODxHrmTsf9BAHC6xxOCAAAgABjxtvKYzUzj/Y/xXwAAEAAMeg4Bxn8EAAABAEAAcN4fz/22NPY/CAAAAoChL+YQYPxHAAAQAIx+eAYQABjNuhsbf/obAgCAAGADgLuPAMCY1trb2P8gABgDcd8RAIg5BBj/EQAMg7jjCAAAAgDju2WHY/+DAGAngHuNAAAgABgMq1i2yem6/zH+IwAAAgAOAcZ/BAAAAQBAAAhjC2T/gwAAIAA4BMQcAoz/CAAAAoBDAO4mAgDVXd/w+NPfEAAABIBg9gbuIwIArUzteex/EAAwPLqDCADEHAKM/wgAGCHdOwQAAAGAfv7e+dj/IABwmU2Cu4YAACAAGCfrO29+Wu5/jP8IAACT9ofjyVVg1siM8Z8enlwCYBzPr+//8x/7fHtxrQQASPnoT/1XxGAxKyDmsQUaXKH9z4LvvmOBEwCQNe/P/V9WAicAHAKM/ymffgcCJwDAp//rX1QGrvDvAdBtzHRffP3H+as7AQAG/+3/NhwFnACA0NHbUUAAWIctkDtS8WurAV9YAQFBH1nrICcAHALci+gR21FAAIDcr6oGCAAOAe5C7vdUAwQAQAAAwkbp8EOAAHATWyDXv/o3NLkBAgCkfz1jGyAAOAS48jgBAKQOzpmHAAHAKOqa+2KGNkAAAEIJAGBYDj0ECADrsAVytREAwPjv1wkAxlJcZwQAAAHAcErhK5ywIcnZAgkAgBMAAAIAi9kCNb62ObuRkF8qAABOAOAQ4KoiAAAIABhXXc/dLu/PyUn4vQIA4AQAgADA7WyBXEkEAAABwOiKa4gAACAAGGBx9RAAAAQAAAGgNnsM1w0BAEAAMMziiiEAQAmfby9+rwCAkda1QgAAEAAABAAus9mofpVy/jFAyC8VAAAnAHAIcH0QAICLEnYjOZsuAcCQ68rgBACAAABM6b0hifoXngWADdh1uCYIAGBM9rsEAAOvqwECABiW/SIBwNjrOvhi+i0CAIAAAAZnv0IAqM0WqMEVqP71jP36CwAQ/Q1N/voLAEZgvx0BAAgbpcPHfwHAIOxXh35Pff0FAEj8qvr6n+0Px5OrAKzr+fXdp98JAHAU8HclAIAG+PsZiRUQcF+br4N8+p0AgMTvr6+/EwAQdxTw6RcAIC4DPv0CAGSVwHdfAICsEvjuCwAQFAMffQEAYDn/N1AAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAAAXAJAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAAAQAAAEAQAAAEAAABAAAAQCgtj9peO1sHxxTMwAAAABJRU5ErkJggg=="


def escrever_app(docs):
    """Arquivos para instalar o painel como aplicativo no celular."""
    docs.mkdir(exist_ok=True)
    (docs / "manifest.webmanifest").write_text(json.dumps({
        "name": "Dashboard de Vagas", "short_name": "Vagas", "start_url": ".", "scope": ".", "display": "standalone",
        "background_color": "#14171a", "theme_color": "#1565c0",
        "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}]}, ensure_ascii=False), "utf-8")
    (docs / "sw.js").write_text('self.addEventListener("install",function(){self.skipWaiting()});'
                                'self.addEventListener("activate",function(e){e.waitUntil(clients.claim())});'
                                'self.addEventListener("fetch",function(){});\n', "utf-8")
    (docs / "icon-192.png").write_bytes(base64.b64decode(ICONE_192))
    (docs / "icon-512.png").write_bytes(base64.b64decode(ICONE_512))



def _norm(t):
    import unicodedata
    t = unicodedata.normalize("NFD", (t or "").lower())
    return re.sub(r"[^a-z0-9 ]+", " ", "".join(c for c in t if unicodedata.category(c) != "Mn"))


def _controle_ao_vivo(lista, descartes):
    """Teste de controle AO VIVO: toda vaga que o Chrome leu nos últimos 2 dias e cujo título é do seu perfil
    deve estar no painel ou ter um motivo de descarte. 'Sem destino' = vaga que sumiu no caminho (defeito a corrigir)."""
    try:
        d = json.loads((RAIZ / "dados" / "coletor_local.json").read_text("utf-8"))
    except Exception:
        return None
    hoje = dt.datetime.now().date()
    painel_u = {v.get("url") for v in lista} | {t.get("url") for v in lista for t in (v.get("tambem") or [])}   # inclui as repetidas juntadas a uma vaga do painel
    painel_t = {_norm(v.get("titulo", "")) + "|" + _norm(v.get("empresa", "")) for v in lista}
    painel_tl = {_norm(v.get("titulo", "")) + "|" + _norm(v.get("local", "")) for v in lista if v.get("local")}
    desc_u = {x.get("url"): x.get("motivo", "") for x in descartes if x.get("url")}
    desc_t = {_norm(x.get("titulo", "")): x.get("motivo", "") for x in descartes if x.get("titulo")}
    tot, no_painel, outra_fonte, motivos, perdidas = 0, 0, 0, {}, []
    vistos = set()
    for v in d.get("vagas", []):
        dia = (v.get("visto_em") or "")[:10]
        try:
            if (hoje - dt.datetime.strptime(dia, "%Y-%m-%d").date()).days > 2:
                continue
        except Exception:
            continue
        tit = v.get("titulo", "")
        if not nivel(tit) or LISTA_RE.search(tit) or v.get("url") in vistos:
            continue
        vistos.add(v.get("url"))
        tot += 1
        kt = _norm(tit) + "|" + _norm(v.get("empresa", ""))
        if v.get("url") in painel_u:
            no_painel += 1
        elif kt in painel_t or (_norm(tit) + "|" + _norm(v.get("local", ""))) in painel_tl:
            outra_fonte += 1
        else:
            m = desc_u.get(v.get("url")) or desc_t.get(_norm(tit))
            if m:
                motivos[m[:60]] = motivos.get(m[:60], 0) + 1
            else:
                perdidas.append((tit[:70] + " · " + (v.get("empresa") or v.get("local") or "")[:30]))
    return {"lidas_pelo_chrome": tot, "no_painel": no_painel, "ja_no_painel_por_outra_fonte": outra_fonte,
            "descartadas": motivos, "sem_destino": perdidas[:15], "n_sem_destino": len(perdidas)}


def teste_controle(lista, descartes, resultado):
    """Confere vagas reais conhecidas (controle.json) contra o que o robô viu nesta rodada."""
    p = RAIZ / "controle.json"
    if not p.exists():
        return None
    try:
        itens = json.loads(p.read_text("utf-8")).get("vagas", [])
    except Exception:
        return None
    saida = []
    for it in itens:
        emp, cargo = _norm(it["empresa"]).strip(), [w for w in _norm(it["cargo"]).split() if len(w) > 3]
        achou, estado, onde = None, "Não vista", ""
        for v in lista:
            txt = _norm(v.get("titulo", "") + " " + v.get("empresa", ""))
            if emp in txt and sum(w in txt for w in cargo) >= max(1, len(cargo) - 1):
                achou, estado, onde = v, "No painel", v.get("fonte", ""); break
        if not achou:
            for d in descartes:
                txt = _norm(d.get("titulo", "") + " " + d.get("fonte", ""))
                if emp in txt and sum(w in txt for w in cargo) >= 1:
                    estado, onde = "Vista, mas descartada: " + d.get("motivo", ""), d.get("fonte", ""); break
        saida.append({"empresa": it["empresa"], "cargo": it["cargo"], "onde_existe": it.get("onde", ""),
                      "estado": estado, "fonte": onde, "url": achou["url"] if achou else ""})
    vistas = sum(1 for s in saida if s["estado"] != "Não vista")
    ao_vivo = _controle_ao_vivo(lista, descartes)
    lidos = sum(1 for r in resultado if r.get("grupo") == "Agregador" and (r.get("prof") or {}).get("chegou_lista"))
    return {"total": len(saida), "vistas": vistas, "no_painel": sum(1 for s in saida if s["estado"] == "No painel"),
            "agregadores_lidos": lidos, "agregadores_total": sum(1 for r in resultado if r.get("grupo") == "Agregador"),
            "ao_vivo": ao_vivo, "itens": saida, "data": json.loads(p.read_text("utf-8")).get("data", "")}


def resumo_madrugada(resultado, agora):
    """Resumo da última rodada profunda (02h–05h): o que testou, o que resolveu e o que ainda falha.
    Rodadas de dia não apagam: mostram o último resumo guardado em dados/madrugada.json."""
    arq = RAIZ / "dados" / "madrugada.json"
    fez = [r for r in resultado if "madrugada:" in (r.get("detalhe") or "") or (r.get("obs") or {}).get("modos_ok") is not None]
    if fez:
        resolveu = [r["nome"] for r in fez if "deu certo na tentativa extra" in (r.get("detalhe") or "")
                    and r.get("status", "").startswith(("OK", "Carregou, sem vaga", "Carregou, vagas", "Carregou, só"))]
        sem = [{"nome": r["nome"], "url": r.get("url", ""), "erro": ((r.get("obs") or {}).get("eventos") or [{}])[-1].get("erro") or r.get("detalhe", "")[:80]}
               for r in fez if "2 tentativas extras sem sucesso" in (r.get("detalhe") or "")]
        modos = {}
        for r in fez:
            m = (r.get("obs") or {}).get("melhor")
            if m:
                modos[m] = modos.get(m, 0) + 1
        out = {"quando": agora.strftime("%d/%m/%Y %H:%M"), "testadas": len(fez), "abriram": sum(1 for r in fez if r.get("status") != "Falhou"),
               "resolveram": resolveu[:60], "sem_sucesso": sem[:80], "resgatadas": sum(1 for r in fez if r.get("resgate")),
               "abriram_sem_lista": sum(1 for r in fez if r.get("status", "").startswith(("Não achou a lista", "Carregou sem lista"))),
               "caca_tentativas": sum((r.get("caca") or {}).get("tent", 0) for r in fez),
               "caca_achou": [r["nome"] for r in fez if r.get("url_alternativa")][:40],
               "modos": modos}
        try:
            arq.parent.mkdir(exist_ok=True)
            arq.write_text(json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
        except Exception:  # noqa
            pass
        return out
    try:
        return json.loads(arq.read_text("utf-8"))
    except Exception:  # noqa
        return None



def resumo_ritmo(resultado):
    """Quantas fontes estão em cada ritmo nesta rodada e quais descansaram."""
    c = {"quente": 0, "morna": 0, "fria": 0}
    desc = []
    for r in resultado:
        if r.get("ritmo") in c:
            c[r["ritmo"]] += 1
        if str(r.get("status", "")).startswith("Não rodou (ritmo)"):
            desc.append({"nome": r["nome"], "ritmo": r.get("ritmo", "")})
    c["descansando"] = desc[:60]
    c["total_descansando"] = len(desc)
    return c


def resultado_por_nome(por_ordem):
    """nome da fonte -> status da rodada (para saber se a fonte abriu normalmente)."""
    return {r["nome"]: r.get("status", "") for r in por_ordem.values()}


def fonte_abriu(status):
    return str(status).startswith(("OK", "Carregou, "))


def acompanhar_ausentes(vagas, status_fonte, dia, fora=()):
    """Guarda as vagas vistas (dados/vagas_vistas.json) e conta quantas rodadas seguidas cada uma sumiu da lista da
    própria fonte QUANDO a fonte abriu normalmente (fonte que falhou não conta). Sumiu 1-2 rodadas: continua na lista com
    aviso. Sumiu AUSENCIAS_MAX rodadas: vai para 'Encerradas' (fica ENCERRADAS_DIAS dias). Também manda para 'Encerradas'
    a vaga cuja página diz que foi encerrada ou cujo prazo venceu. Nunca apaga nada sem registrar o motivo."""
    caminho = RAIZ / "dados" / "vagas_vistas.json"
    try:
        est = json.loads(caminho.read_text("utf-8")) if caminho.exists() else {}
    except (ValueError, OSError):
        est = {}
    vistas, enc = est.get("vistas", {}), est.get("encerradas", {})
    for _d in (vistas, enc):      # Jobsora/Jobrapido excluídos: some também da memória das vagas já vistas
        for _u in [u for u in _d if "jobsora" in u.lower() or "jobrapido" in u.lower()]:
            del _d[_u]
    _bu, _ = bloqueios_aprendidos()
    _bn = {_nuc(x) for x in _bu}
    for _u in [u for u in list(vistas) if _nuc(u) in _bn]:
        del vistas[_u]          # você bloqueou esta vaga (mesmo que o link venha escrito de outro jeito): sai também da memória de vagas já vistas
    atuais = dict(vagas)
    for x in fora:     # vaga que você já tinha visto e que agora a página diz estar encerrada
        u = x.get("url")
        if u in vistas and str(x.get("motivo", "")).startswith("Vaga encerrada"):
            enc[u] = {"v": vistas[u].get("v") or {}, "em": dia, "motivo": x["motivo"].replace("Vaga encerrada (", "").rstrip(")")}
            del vistas[u]
        elif u in vistas and str(x.get("motivo", "")).startswith(("Salário até", "Interior do RS com salário")):
            del vistas[u]              # o salário foi lido agora e está abaixo do mínimo: sai já, sem esperar 3 rodadas
    chaves_atuais = {chave_dup(v) for v in atuais.values() if chave_dup(v)} | {chave_tok_emp(v) for v in atuais.values() if chave_tok_emp(v)}
    carregadas, ausentes = {}, 0
    for url, rec in list(vistas.items()):
        if url in atuais:
            continue
        antiga = rec.get("v") or {}
        if LISTA_RE.search(antiga.get("titulo", "")) or LISTA_URL_RE.search(url):
            del vistas[url]          # página de lista ou de salários que entrou como vaga antes do filtro
            continue
        if (chave_dup(antiga) and chave_dup(antiga) in chaves_atuais) or (chave_tok_emp(antiga) and chave_tok_emp(antiga) in chaves_atuais):
            del vistas[url]          # é a mesma vaga com outro endereço: já está na lista
            continue
        try:
            _sem = (dt.date.fromisoformat(dia) - dt.date.fromisoformat(str(rec.get("ult") or dia)[:10])).days
        except ValueError:
            _sem = 0
        if _sem > 7:
            enc[url] = {"v": antiga, "em": dia, "motivo": f"sem confirmação da fonte há {_sem} dias"}
            del vistas[url]
            continue
        if fonte_abriu(status_fonte.get(antiga.get("fonte", ""), "")):
            rec["aus"] = rec.get("aus", 0) + 1
        if rec.get("aus", 0) >= AUSENCIAS_MAX:
            enc[url] = {"v": antiga, "em": dia, "motivo": f"sumiu da lista da fonte por {AUSENCIAS_MAX} rodadas seguidas"}
            del vistas[url]
            continue
        try:
            pontuar(antiga)          # a idade da vaga continua contando
        except Exception:
            pass
        try:
            _id = (hoje_brt() - dt.date.fromisoformat(antiga.get("data_iso") or "")).days
        except ValueError:
            _id = 0
        if _id > VAGA_VELHA_DIAS:
            enc[url] = {"v": antiga, "em": dia, "motivo": f"publicada há {_id} dias (limite {VAGA_VELHA_DIAS})"}
            del vistas[url]
            continue
        if antiga.get("nota") is not None:
            antiga["nivel"] = "Alta" if antiga["nota"] >= 80 else "Média"
        if antiga.get("nota", 100) < NOTA_MIN:
            enc[url] = {"v": antiga, "em": dia, "motivo": f"velha demais: a nota caiu abaixo de {NOTA_MIN}"}
            del vistas[url]
            continue
        if antiga.get("link_status") == "nao_abre" and any(h in urlparse(url).netloc.lower() for h in HOSTS_NAO_TESTAR):
            antiga["link_status"] = "nao_testado"      # esse site bloqueia o robô: "não abre" era só o bloqueio, não um link quebrado
        antiga["ausente"] = rec.get("aus", 0)
        antiga["nova"] = False
        carregadas[url] = antiga
        if rec.get("aus", 0):
            ausentes += 1
    for url, v in atuais.items():
        if v.get("encerrada"):
            enc[url] = {"v": dict(v), "em": dia, "motivo": v.get("encerrada_motivo") or "prazo de inscrição vencido"}
            vistas.pop(url, None)
            continue
        vistas[url] = {"v": {k: x for k, x in v.items() if k not in ("tambem", "ausente")}, "ult": dia, "aus": 0}
    for url in list(enc):
        try:
            if (hoje_brt() - dt.date.fromisoformat(enc[url]["em"])).days > ENCERRADAS_DIAS:
                del enc[url]
        except ValueError:
            del enc[url]
    for url in list(vistas):
        if url in enc:
            del vistas[url]
    caminho.parent.mkdir(exist_ok=True)
    caminho.write_text(json.dumps({"vistas": vistas, "encerradas": enc}, ensure_ascii=False), "utf-8")
    saida = {u: v for u, v in atuais.items() if not v.get("encerrada")}
    for u, v in carregadas.items():
        saida.setdefault(u, v)
    lista_enc = [{"titulo": e["v"].get("titulo", ""), "empresa": e["v"].get("empresa", ""), "local": e["v"].get("local", ""),
                  "fonte": e["v"].get("fonte", ""), "url": u, "encerrada_em": e["em"], "motivo": e["motivo"]}
                 for u, e in sorted(enc.items(), key=lambda kv: kv[1]["em"], reverse=True)][:150]
    return saida, lista_enc, ausentes


def montar(parciais, fontes):
    """Junta os lotes, atualiza o histórico e gera o painel (docs/index.html)."""
    agora = dt.datetime.now(BRT)
    carimbo, dia = agora.strftime("%d/%m/%Y %H:%M"), agora.strftime("%Y-%m-%d")
    hist_path = RAIZ / "dados" / "historico.json"
    hist = json.loads(hist_path.read_text("utf-8")) if hist_path.exists() else {"vagas": {}, "execucoes": []}
    primeira_rodada = not hist.get("vagas")

    por_ordem = {r["ordem"]: r for p in parciais for r in p["resultado"]}
    for r_ in por_ordem.values():           # placar da busca aberta: guarda no repositório e não deixa ir para o painel
        ba_ = r_.get("busca_aberta")
        if isinstance(ba_, dict) and ba_.get("estado"):
            try:
                (RAIZ / "dados").mkdir(exist_ok=True)
                (RAIZ / "dados" / "busca_aberta.json").write_text(json.dumps(ba_.pop("estado"), ensure_ascii=False, indent=1), "utf-8")
            except Exception:  # noqa
                ba_.pop("estado", None)
    try:                                    # lista de fontes ilegíveis para a extensão do Chrome (dados/fontes_coletor.json)
        fc_p = RAIZ / "dados" / "fontes_coletor.json"
        fc_ant = (json.loads(fc_p.read_text("utf-8")).get("fontes") if fc_p.exists() else []) or []
        fc_nova = fontes_para_coletor(list(por_ordem.values()), fc_ant, spam_dominios(), hoje_brt().isoformat())
        (RAIZ / "dados").mkdir(exist_ok=True)
        fc_p.write_text(json.dumps({"gerado_em": hoje_brt().isoformat(), "fontes": fc_nova}, ensure_ascii=False, indent=1), "utf-8")
    except Exception as e_:  # noqa
        print("fontes_coletor.json não atualizado:", str(e_)[:80])
    resumo_coletor = None
    for r_ in por_ordem.values():
        if isinstance(r_.get("coletor_local"), dict):
            resumo_coletor = r_["coletor_local"]
    vagas, fora_vistas, fora = {}, set(), []
    for p in sorted(parciais, key=lambda p: p["lote"]):
        for v in p["vagas"]:
            antigo = vagas.get(v["url"])
            if antigo is None or v.get("ordem", 10 ** 9) < antigo.get("ordem", 10 ** 9):
                vagas[v["url"]] = v
        for x in p["fora"]:
            if x["url"] not in fora_vistas and x["url"] not in vagas:
                fora_vistas.add(x["url"]); fora.append(x)

    for u in [u for u in vagas if "jobsora" in u.lower() or "jobrapido" in u.lower()]:
        del vagas[u]          # Jobsora e Jobrapido não são usados (pedido do André)
    for u in [u for u, v in vagas.items() if (re.search(r"empregos\.com\.br", u, re.I) and not re.search(r"empregos\.com\.br/vaga/\d+", u, re.I))
              or re.search(r"/profissao/|/formulario-curriculo|/empresa/", u, re.I) or re.match(r"\s*o que faz\b", str(v.get("titulo", "")), re.I)]:
        del vagas[u]          # Empregos.com.br: só /vaga/<número> é vaga; /vagas/<cargo> é lista, /profissao/ é artigo, /empresa/ é página da empresa
    bl_urls, bl_firmes = bloqueios_aprendidos()
    bl_nuc = {_nuc(x) for x in bl_urls}
    bloqueadas_n = 0
    for u in list(vagas):
        v = vagas[u]
        if u.split("#")[0] in bl_urls or _nuc(u) in bl_nuc or (bl_firmes and chave_dup(v) in bl_firmes):
            del vagas[u]                # o André mandou nunca mais mostrar / link inválido (bloqueios.json)
            bloqueadas_n += 1
    vagas, encerradas_lista, ausentes_n = acompanhar_ausentes(vagas, resultado_por_nome(por_ordem), dia, fora)
    # a mesma vaga vinda de várias fontes/empresas vira um cartão só (os outros links ficam em "Também em")
    unicos, firmes, soltas, repetidas = {}, {}, {}, 0
    toks_emp, toks_cid, aprendidas = {}, {}, repetidas_aprendidas()
    por_motivo = {"mesma empresa": 0, "palavras iguais": 0, "aprendida com você": 0, "sem empresa": 0}
    for url, v in sorted(vagas.items(), key=lambda kv: kv[1].get("ordem", 10 ** 9)):
        kf, ks_ = chave_dup(v), chave_solta(v)
        kte, ktc = chave_tok_emp(v), chave_tok_cid(v)
        g, provavel, motivo = None, False, ""
        if kf and kf in firmes:
            g, motivo = firmes[kf], "mesma empresa"
        elif ks_ and ks_ in soltas and (ks_ in aprendidas or ktc in aprendidas):
            g, motivo = soltas[ks_], "aprendida com você"          # você marcou como repetida: junta mesmo com empresas diferentes
        elif ktc and ktc in toks_cid and ktc in aprendidas:
            g, motivo = toks_cid[ktc], "aprendida com você"
        elif kte and kte in toks_emp:
            g, motivo = toks_emp[kte], "palavras iguais"          # mesmo cargo escrito com outra ordem/enfeite, mesma empresa
        elif ks_ and ks_ in soltas:
            cand = soltas[ks_]
            # sem empresa conhecida em um dos lados: provavelmente é a mesma vaga publicada por agência
            if not empresa_base(v.get("empresa", "")) or not empresa_base(cand.get("empresa", "")):
                g, provavel, motivo = cand, True, "sem empresa"
        if g is None and ktc and ktc in toks_cid:
            cand = toks_cid[ktc]
            if not empresa_base(v.get("empresa", "")) or not empresa_base(cand.get("empresa", "")):
                g, provavel, motivo = cand, True, "sem empresa"
        if g is not None:
            g.setdefault("tambem", []).append({"fonte": v["fonte"], "url": url, "provavel": provavel, "motivo": motivo})
            por_motivo[motivo] = por_motivo.get(motivo, 0) + 1
            if v.get("data_iso") and not g.get("data_iso"):
                g["data_iso"] = v["data_iso"]
            if not empresa_base(g.get("empresa", "")) and empresa_base(v.get("empresa", "")):
                g["empresa"] = v["empresa"]
            repetidas += 1
            continue
        unicos[url] = v
        if kf:
            firmes[kf] = v
        if ks_:
            soltas.setdefault(ks_, v)
        if kte:
            toks_emp.setdefault(kte, v)
        if ktc:
            toks_cid.setdefault(ktc, v)
    vagas = unicos
    REP_RESUMO.update({"total": repetidas, "motivos": por_motivo, "aprendidas": len(aprendidas)})
    print(f"Vagas repetidas entre fontes juntadas: {repetidas} {por_motivo}")

    resultado = []
    for i, f in enumerate(fontes):
        r = por_ordem.get(i) or {"nome": f["nome"], "url": f.get("url", ""), "tipo": f["tipo"],
                                 "grupo": f.get("grupo", ""), "status": "Não rodou nesta rodada",
                                 "detalhe": "O lote desta fonte deu erro (veja a aba Actions)", "vagas": 0}
        r["vagas"] = sum(1 for v in vagas.values() if v["fonte"] == r["nome"])
        r["minha_lista"] = bool(f.get("minha_lista"))
        if r["status"].startswith("OK") and r["vagas"] == 0:
            r["status"] = "Carregou, vagas já listadas por outra fonte"
        resultado.append(r)

    hf = hist.setdefault("fontes", {})
    for r in resultado:
        if r.get("pausada") or r["status"].startswith("Não rodou") or r["tipo"] != "pagina":
            continue
        h = hf.setdefault(r["nome"], {"falhas": 0, "tentou": dia})
        h["tentou"] = dia
        h["falhas"] = h["falhas"] + 1 if r["status"] == "Falhou" else 0
        if r["status"] == "Falhou":
            fd = h.setdefault("falha_dias", [])
            if dia not in fd:
                fd.append(dia)
            del fd[:-5]
        else:
            h["falha_dias"] = []              # voltou a abrir: zera (vale por DIAS diferentes, não por rodadas do mesmo dia)
        h["rodadas"] = h.get("rodadas", 0) + 1
        h["vagas_total"] = h.get("vagas_total", 0) + r["vagas"]
        if r["status"] in STATUS_LE:
            h["leu"] = h.get("leu", 0) + 1          # a lista foi realmente lida (sem isso, "0 vagas" pode ser só página ilegível)
        if r["vagas"] > 0:
            h["ultima_vaga"] = dia
    paradas_lista = atualizar_paradas(resultado, hf, dia)

    ap = RAIZ / "dados" / "aprendizado.json"
    try:
        mem = json.loads(ap.read_text("utf-8")) if ap.exists() else {}
    except Exception:  # noqa
        mem = {}
    for _n in EXCLUIDAS:
        mem.pop(_n, None)
    for _n, _u in EDITADAS.items():       # editada por você: começa o aprendizado do zero com o endereço novo (uma vez só)
        if (mem.get(_n) or {}).get("editada_para") != _u:
            mem[_n] = {"primeiro": dia, "dias": [], "rodadas": 0, "lidas_ok": 0, "dias_lista": 0, "candidatos": 0, "aceitos": 0,
                       "erros": {}, "licoes": [], "dias_lista_set": [], "editada_para": _u}
    mem = atualizar_aprendizado(mem, resultado, dia)
    ap.parent.mkdir(exist_ok=True)
    ap.write_text(json.dumps(mem, ensure_ascii=False, indent=1), "utf-8")
    aprendizado = resumo_aprendizado(mem, resultado)
    lg = RAIZ / "dados" / "investigacao.json"
    try:
        ledger = json.loads(lg.read_text("utf-8")) if lg.exists() else {}
    except Exception:  # noqa
        ledger = {}
    for _n in list(EXCLUIDAS) + [n for n, u in EDITADAS.items() if (ledger.get(n) or {}).get("url") not in ("", None, u)]:
        ledger.pop(_n, None)           # excluída sai de vez; editada começa a investigação do zero com o endereço novo
    ledger = atualizar_ledger(ledger, resultado, dia)
    lg.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), "utf-8")
    investigacao = resumo_ledger(ledger, resultado)
    ag_p = RAIZ / "dados" / "agente.json"
    try:
        ag_L = json.loads(ag_p.read_text("utf-8")) if ag_p.exists() else {}
    except Exception:  # noqa
        ag_L = {}
    for _n in EXCLUIDAS:
        ag_L.pop(_n, None)
    for _n, _u in EDITADAS.items():
        if (ag_L.get(_n) or {}).get("editada_para") != _u:
            ag_L[_n] = {"primeira": dia, "tentativas": 0, "noites": [], "banco": 0, "banco_dias": [], "ats": [], "achou": None, "rodadas": 0,
                        "email_rh": [], "editada_para": _u}
    try:
        import agente
        ag_L = agente.atualizar(ag_L, resultado, dia, PROFUNDO)
        ag_p.write_text(json.dumps(ag_L, ensure_ascii=False, indent=1), "utf-8")
        api_ok = any(r.get("plataforma") == "api_agregadores" and r.get("status", "").startswith(("OK", "Carregou")) for r in resultado)
        agente_audit = agente.resumo(resultado, ag_L, investigacao["lista"], api_ok)
    except Exception as e:  # noqa
        agente_audit = {"lista": [], "contagem": {}, "tentativas_total": 0, "fontes": 0, "erro": str(e)[:120]}
    sug_audit = {"lista": [], "resumo": None}
    try:
        import descoberta
        sp = RAIZ / "dados" / "sugestoes.json"
        if PROFUNDO or os.environ.get("DESCOBRIR") == "1":
            resumo_d, lista_d = descoberta.descobrir(fontes, empresas_para_descoberta([v_ for p_ in parciais for v_ in p_.get("vagas", [])]), DECISOES["sugestoes_tratadas"], sp,
                                                     plataformas_det(), nivel, busca_na_web, hoje=dia)
            sug_audit = {"lista": lista_d[-30:], "resumo": resumo_d, "rodou_em": dia}
        elif sp.exists():
            _e = json.loads(sp.read_text("utf-8"))
            _t = {x["url"].lower().rstrip("/") for x in DECISOES["sugestoes_tratadas"] if x.get("url")}
            sug_audit = {"lista": [x for x in _e.get("lista", []) if x["url"].lower().rstrip("/") not in _t
                                   and not (descoberta.eh_curinga(x["url"]) and not x.get("conferida_v2"))][-30:], "resumo": None}
    except Exception as e:  # noqa
        sug_audit = {"lista": [], "resumo": None, "erro": str(e)[:120]}
    decisoes_audit = {"raw": DECISOES, "excluidas": [{"nome": n, "url": u} for n, u in EXCLUIDAS.items()],
                      "editadas": [{"nome": n, "url": u} for n, u in EDITADAS.items()]}
    rp = RAIZ / "dados" / "receitas.json"
    try:
        rec = json.loads(rp.read_text("utf-8")) if rp.exists() else {}
    except Exception:  # noqa
        rec = {}
    novas_rec = 0
    for p_ in parciais:
        for x in p_.get("receitas", []):
            lst = rec.setdefault(x["host"], [])
            if not any(y["url"] == x["url"] and y.get("corpo", "") == x.get("corpo", "") for y in lst):
                lst.append(x)
                novas_rec += 1
                del lst[:-6]
    rp.parent.mkdir(exist_ok=True)
    rp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf-8")
    plats = {}
    for r in resultado:
        if r.get("plataforma"):
            plats[r["plataforma"]] = plats.get(r["plataforma"], 0) + 1
    motor = {"plataformas": plats, "receitas_total": sum(len(v) for v in rec.values()), "receitas_hosts": len(rec), "receitas_novas": novas_rec,
             "receitas_usadas": [r["nome"] for r in resultado if "receita aprendida" in (r.get("resgate") or "")],
             "site_diz_vazio": [r["nome"] for r in resultado if r.get("estado_pagina") == "vazia"],
             "site_exige_login": [r["nome"] for r in resultado if r.get("estado_pagina") == "login"],
             "sem_leitor": sorted({(r["nome"], r["plataforma"]) for r in resultado if r.get("plataforma") in
                                   ("recrutei", "kenoby", "pandape", "inhire", "workable", "smartrecruiters", "teamtailor", "abler", "cloudflare_desafio")
                                   and not r["status"].startswith(("OK", "Carregou, sem vaga"))})}
    motor["sem_leitor"] = [list(x) for x in motor["sem_leitor"]]

    lista, novas_alta = [], []
    for url, v in vagas.items():
        chv = chave_solta(v)
        visto = hist.setdefault("chaves", {}).get(chv) if chv else None
        if url not in hist["vagas"] and visto and visto.get("primeira") != dia:
            # a mesma vaga já tinha aparecido (em outra fonte/empresa) em dia anterior: não é novidade
            hist["vagas"][url] = {"primeira": visto["primeira"], "avisada": True, "repetida_de": visto.get("url", "")}
            v["ja_vista_em"] = visto["primeira"]
        h = hist["vagas"].setdefault(url, {"primeira": dia})
        h.update({"titulo": v["titulo"], "ultima": dia})
        if chv and chv not in hist["chaves"]:
            hist["chaves"][chv] = {"primeira": h["primeira"], "url": url}
        v["nova"] = h["primeira"] == dia
        v["primeira"] = h["primeira"]
        v["parada"] = vaga_parada(v, h, dia)
        v["temp"] = termometro_vaga(v)
        if v["nivel"] == "Alta" and not h.get("avisada"):
            if primeira_rodada:
                h["avisada"] = True       # na 1ª rodada não manda aviso de tudo de uma vez
            else:
                novas_alta.append(v)
        lista.append(v)
    lista.sort(key=lambda v: (bool(v.get("ausente")), (v.get("parada") or {}).get("nivel") == "alto", v["nivel"] != "Alta", -len(v.get("comp", [])), not v["nova"]))
    termo_sites = termometro_sites(lista, hist, dia)
    nivel_site = {t["nome"]: t["nivel"] for t in termo_sites}
    for v in lista:
        v["temp"]["site"] = nivel_site.get((v.get("fonte") or "?").split(" – ")[0], "sem dados")
    for v in novas_alta[:20]:
        hist["vagas"][v["url"]]["avisada"] = True
    escrever_aviso(novas_alta[:20], len(novas_alta), carimbo)

    contar = lambda *pref: sum(1 for r in resultado if r["status"].startswith(pref))
    saude = {"total": len(resultado), "ok": contar("OK"), "sem_vaga": contar("Carregou, "),
             "sem_leitura": contar("Carregou sem lista", "Não achou", "Abriu a página"), "falhou": contar("Falhou"), "pausadas": contar("Pausada"),
             "nao_lidas": contar("Não lida", "Não rodou", "Sem link") - contar("Não rodou (ritmo)"),
             "descansando": contar("Não rodou (ritmo)")}
    # Sugestão de limpeza = só o veredito do aprendizado (mínimo de dias de observação); nada some sozinho.
    limpeza = [{"nome": x["nome"], "url": x["url"], "grupo": x["grupo"], "rodadas": x["rodadas"]}
               for x in aprendizado["lista"] if x["cat"] == "excluir"]

    aud = {}
    for v in lista:
        a = aud.setdefault(v["fonte"], {"fonte": v["fonte"], "total": 0, "ok": 0, "incerto": 0, "login": 0, "nao_abre": 0,
                                        "nao_testado": 0, "geral": 0, "exemplos": []})
        a["total"] += 1
        a[v.get("link_status", "nao_testado")] = a.get(v.get("link_status", "nao_testado"), 0) + 1
        if v.get("link_status") in ("incerto", "login", "nao_abre") and len(a["exemplos"]) < 3:
            a["exemplos"].append({"titulo": v["titulo"], "url": v["url"], "status": v["link_status"]})
    for x in fora:
        if x["motivo"].startswith("O link leva"):
            a = aud.setdefault(x["fonte"], {"fonte": x["fonte"], "total": 0, "ok": 0, "incerto": 0, "login": 0, "nao_abre": 0,
                                            "nao_testado": 0, "geral": 0, "exemplos": []})
            a["geral"] += 1
            a["total"] += 1
            if len(a["exemplos"]) < 3:
                a["exemplos"].append({"titulo": x["titulo"], "url": x["url"], "status": "geral"})
    auditoria = sorted((a for a in aud.values() if a["total"] - a["ok"] - a["nao_testado"] > 0),
                       key=lambda a: -(a["total"] - a["ok"] - a["nao_testado"]))

    hist["execucoes"] = (hist["execucoes"] + [{"quando": carimbo, "vagas": len(lista),
                         "fontes_ok": sum(1 for r in resultado if r["status"].startswith(("OK", "Carregou, sem")))}])[-60:]
    hist_path.parent.mkdir(exist_ok=True)
    hist_path.write_text(json.dumps(hist, ensure_ascii=False, indent=1), "utf-8")

    # ---- auditoria geral: o que a busca REALMENTE fez
    desc_todos = [dict(x, fonte=r["nome"]) for r in resultado for x in r.get("descartes_titulo", [])]
    todos_desc, _vd = [], set()
    for x in [dict(x) for x in fora] + desc_todos:
        k = (x["titulo"], x["motivo"])
        if k not in _vd:
            _vd.add(k); todos_desc.append(x)
    n = len(lista)
    cont = lambda k: sum(1 for v in lista if v.get("link_status") == k)
    qual = {"vagas": n, "lidas": sum(1 for v in lista if v.get("lida")), "link_ok": cont("ok"), "link_incerto": cont("incerto"),
            "link_login": cont("login"), "link_nao_abre": cont("nao_abre"), "link_nao_testado": cont("nao_testado"),
            "geral_descartadas": sum(1 for x in fora if x["motivo"].startswith("O link leva")),
            "abertas": sum(1 for v in lista if v.get("verificada"))}
    trilhas = [{"nome": r["nome"], "grupo": r["grupo"], "status": r["status"], "cadastrada": r.get("url", ""), "vagas": r["vagas"],
                "trilha": [dict(t, amostra=t["amostra"][:4]) for t in r["trilha"][:6]]} for r in resultado if r.get("trilha")]
    prof = [{"nome": r["nome"], "grupo": r["grupo"], "status": r["status"], "vagas": r["vagas"], **r["prof"]}
            for r in resultado if r.get("prof")]
    funil = {"fontes": len(resultado), "lidas": sum(1 for r in resultado if r.get("prof")),
             "links": sum(p["links"] for p in prof), "candidatos": sum(p["candidatos"] for p in prof),
             "aceitos": sum(p["aceitos"] for p in prof), "paginas": sum(p["paginas"] for p in prof),
             "chegou_lista": sum(1 for p in prof if p.get("chegou_lista")),
             "fora_rs": sum(1 for x in fora if x["motivo"].startswith("Fora do RS")),
             "outros_descartes": sum(1 for x in fora if not x["motivo"].startswith("Fora do RS")),
             "no_painel": n}
    suspeitas = []
    for r in resultado:
        if r.get("grupo") == "Favorita" and r["status"].startswith(("Falhou", "Carregou sem lista", "Pausada")):
            suspeitas.append(f"Favorita “{r['nome']}”: {r['status']} — não dá para dizer que não há vaga lá")
        p = r.get("prof")
        if p and not p.get("chegou_lista") and r["status"].startswith(("Não achou", "Abriu a página")) and r.get("grupo") == "Favorita":
            suspeitas.append(f"Favorita “{r['nome']}”: o robô não chegou à lista de vagas ({len(r['trilha'])} página(s) visitada(s)) — cadastre o link direto da lista em fontes.json")
        if p and p["links"] >= 40 and p["candidatos"] == 0 and p.get("chegou_lista") is not False:
            suspeitas.append(f"“{r['nome']}”: {p['links']} links lidos, nenhum parece cargo — confira se a página lista vagas")
    if qual["link_incerto"]:
        suspeitas.append(f"{qual['link_incerto']} vaga(s) com link “incerto” (abriu, mas não confirmou o cargo na página)")
    amostra = random.sample(lista, min(8, len(lista)))
    minha = [{"nome": r["nome"], "url": r.get("url", ""), "tipo": r["tipo"], "status": r["status"], "vagas": r["vagas"],
              "paginas": (r.get("prof") or {}).get("visitadas", 0), "chegou_lista": (r.get("prof") or {}).get("chegou_lista"),
              "candidatos": (r.get("prof") or {}).get("candidatos", 0), "aceitos": (r.get("prof") or {}).get("aceitos", 0)}
             for r in resultado if r.get("minha_lista")]
    audit_geral = {
        "qualidade": qual, "funil": funil, "trilhas": trilhas, "profundidade": sorted(prof, key=lambda x: -x["candidatos"])[:80],
        "descartes": todos_desc[:500], "total_descartes": len(todos_desc), "suspeitas": suspeitas[:30],
        "amostra": [{"titulo": v["titulo"], "empresa": v.get("empresa", ""), "fonte": v["fonte"], "url": v["url"],
                     "link_status": v.get("link_status"), "lida": v.get("lida"), "nota": v.get("nota"),
                     "aberta": bool(v.get("verificada"))} for v in amostra],
        "controle": teste_controle(lista, todos_desc, resultado), "minha_lista": minha,
        "aprendizado": aprendizado,
        "investigacao": investigacao,
        "fontes_paradas": paradas_lista,
        "agente": agente_audit,
        "motor": motor,
        "sugestoes": sug_audit,
        "decisoes": decisoes_audit,
        "madrugada": resumo_madrugada(resultado, agora),
        "busca_aberta": resumo_busca_aberta(),
        "coletor_local": resumo_coletor, "bloqueadas_painel": bloqueadas_n,
        "repetidas": dict(REP_RESUMO),
        "ritmo": resumo_ritmo(resultado),
        "termometro_sites": termo_sites,
        "paradas": {"alto": sum(1 for v in lista if (v.get("parada") or {}).get("nivel") == "alto"),
                    "medio": sum(1 for v in lista if (v.get("parada") or {}).get("nivel") == "médio")},
        "regras": {"nota_min": NOTA_MIN, "nota_alta": 80, "excluidos": EXCLUIR, "contabil": "contador, analista/coordenador contábil, exige CRC",
                   "local": "só Rio Grande do Sul (e remoto)", "paginas_max": 4, "rolagens_max": 4,
                   "navegador_reserva_max": 40, "abre_link_max": 250}}

    dados = {"gerado": carimbo, "vagas": lista, "fontes": resultado, "execucoes": hist["execucoes"][-14:],
             "fora": fora[:60], "saude": saude, "limpeza": limpeza, "auditoria_links": auditoria, "auditoria": audit_geral,
             "competencias": COMPETENCIAS, "perfil": PERFIL if PERFIL["competencias"] or PERFIL["cargos"] else None,
             "spam_dominios": spam_dominios(), "encerradas": encerradas_lista}
    html = (RAIZ / "modelo.html").read_text("utf-8").replace(
        "__DADOS__", json.dumps(dados, ensure_ascii=False).replace("</", "<\\/"))
    (RAIZ / "docs").mkdir(exist_ok=True)
    (RAIZ / "docs" / "index.html").write_text(html, "utf-8")
    escrever_app(RAIZ / "docs")
    print(f"{len(lista)} vagas ({len(novas_alta)} Alta novas) · {saude['ok']} fontes com vagas · "
          f"{len(parciais)} lotes · {carimbo}")


def opcao(args, nome, padrao=None):
    return args[args.index(nome) + 1] if nome in args else padrao


def empresas_de_portais(limite=40):
    """PARTE A: empresas de vagas vistas em portais que o robô não lê direito (spam, bloqueados, Glassdoor/Infojobs/Catho etc.).
    Viram CONSULTA "<empresa> carreiras" na busca aberta: descobre pelo portal, lê pela página da própria empresa."""
    try:
        vv = json.loads((RAIZ / "dados" / "vagas_vistas.json").read_text("utf-8")).get("vistas") or {}
    except Exception:  # noqa
        return []
    spam = set(spam_dominios())
    nomes = []
    for url, d in vv.items():
        v = (d or {}).get("v") or {}
        emp = (v.get("empresa") or "").strip()
        host = urlparse(url).netloc.lower().replace("www.", "")
        if not emp or "confidencial" in emp.lower() or "gupy.io" in host:
            continue
        if re.search(r"(?i)\brh\b|recursos humanos|people|talentos|recrutamento|consultoria|selec[aã]o|staffing|\bhr\b", emp):
            continue            # intermediária de RH: não tem página de carreira própria com as vagas
        if any(x in host for x in HOSTS_NAO) or host in spam or any(k in host for k in ("glassdoor", "infojobs", "catho", "vagas.com", "indeed", "linkedin")):
            if emp not in nomes:
                nomes.append(emp)
    return nomes[:limite]


def resumo_busca_aberta():
    """Resumo compacto de dados/busca_aberta.json para o painel (aba Auditoria): nada de abrir arquivo no GitHub."""
    try:
        e = json.loads((RAIZ / "dados" / "busca_aberta.json").read_text("utf-8"))
    except Exception:  # noqa
        return None
    ult = e.get("ultimo") or {}
    rs = ult.get("resumo") or {}
    melhores = sorted((p for p in (e.get("placar") or {}).values() if p.get("hits")), key=lambda p: (-p["hits"], p["testes"]))[:6]
    fracas = sum(1 for p in (e.get("placar") or {}).values() if p.get("testes", 0) >= 4 and not p.get("hits"))
    dec = set()
    try:
        d_ = json.loads((RAIZ / "decisoes_fontes.json").read_text("utf-8"))
        dec = {x.get("url", "") for x in (d_.get("sugestoes_tratadas") or [])}
    except Exception:  # noqa
        pass
    return {"dia": ult.get("d", ""), "consultas": rs.get("consultas", 0), "respondeu": rs.get("respondeu", 0), "bloqueado": rs.get("bloqueado", 0),
            "paginas": rs.get("paginas", 0), "aceitas": rs.get("aceitas", 0), "ignoradas": rs.get("ignoradas_portais", 0),
            "ats": e.get("ats") or {}, "listas_abertas": rs.get("listas_abertas", 0),
            "rejeitadas": rs.get("rejeitadas") or {}, "motores": e.get("motores") or {}, "tendencia": e.get("tendencia") or {},
            "testadas_total": len(e.get("placar") or {}), "fracas": fracas,
            "melhores": [{"q": p["q"], "hits": p["hits"], "testes": p["testes"], "tipo": p.get("tipo", "")} for p in melhores],
            "titulos": list((e.get("titulos") or {}))[-8:], "empresas": list((e.get("empresas") or {}))[-8:],
            "sugestoes_fonte": [x for x in (e.get("sugestoes_fonte") or []) if x.get("exemplo") not in dec and ("https://" + x["host"]) not in dec][:10],
            "sugestoes_regra": e.get("sugestoes_regra") or [],
            "rigor": {k: {"n": v.get("n", 0), "amostra": (v.get("amostra") or [])[:4]} for k, v in (e.get("rigor") or {}).items()},
            "amostra_recusadas": (rs.get("amostra") or [])[:6]}


def spam_dominios():
    """Sites que o André marcou como spam no painel (spam_dominios.json). O painel manda as vagas deles para a aba Spam."""
    p = RAIZ / "spam_dominios.json"
    try:
        lista = json.loads(p.read_text("utf-8")) if p.exists() else []
        lista = lista if isinstance(lista, list) else lista.get("dominios", [])
        return sorted({re.sub(r"^www\.", "", str(d).strip().lower()) for d in lista if str(d).strip()})
    except Exception:
        return []


def com_extras(fontes):
    """Junta as fontes que o André cadastrou no painel (fontes_extras.json), sem repetir e sem BNE/Trabalha Brasil/Jobsora."""
    p = RAIZ / "fontes_extras.json"
    if not p.exists():
        return fontes
    try:
        extras = json.loads(p.read_text("utf-8"))
    except Exception:
        return fontes
    norm = lambda u: re.sub(r"^https?://(www\.)?", "", u.strip().lower()).rstrip("/")
    tem = {norm(x.get("url", "")) for x in fontes}
    for x in extras if isinstance(extras, list) else extras.get("fontes", []):
        u = (x.get("url") or "").strip()
        if not u.startswith("http") or norm(u) in tem:
            continue
        if any(b in u.lower() for b in ("bne.com", "trabalhabrasil", "jobsora", "jobrapido")):
            continue
        fontes.append({"nome": (x.get("nome") or urlparse(u).netloc)[:80], "tipo": "pagina", "url": u,
                       "grupo": "Minhas fontes", "minha_lista": True})
        tem.add(norm(u))
    return fontes


# ---------------------------------------------------------------------------
# DECISÕES DO ANDRÉ sobre as fontes (decisoes_fontes.json, gravado pelo painel):
#   excluir  -> a fonte SAI de verdade da busca (nunca mais é aberta nem sugerida);
#   editar   -> troca o endereço e o robô REANALISA do zero (zera o contador da investigação);
#   sugestoes_tratadas -> sugestões de novos sites que ele já adicionou ou recusou.
# ---------------------------------------------------------------------------
DECISOES = {"excluir": [], "editar": [], "sugestoes_tratadas": []}
EDITADAS = {}      # nome -> endereço novo
EXCLUIDAS = {}     # nome -> endereço


def plataformas_det():
    import plataformas
    return plataformas.detectar_plataforma


def aplicar_decisoes(fontes):
    p = RAIZ / "decisoes_fontes.json"
    try:
        d = json.loads(p.read_text("utf-8")) if p.exists() else {}
    except Exception:  # noqa
        d = {}
    for k in DECISOES:
        DECISOES[k] = d.get(k, []) if isinstance(d.get(k, []), list) else []
    norm = lambda u: re.sub(r"^https?://(www\.)?", "", str(u or "").strip().lower()).rstrip("/")
    ex_u = {norm(x.get("url")) for x in DECISOES["excluir"] if x.get("url")}
    ex_n = {x.get("nome") for x in DECISOES["excluir"] if x.get("nome")}
    ed = DECISOES["editar"]
    out = []
    for f in fontes:
        if norm(f.get("url")) in ex_u or f.get("nome") in ex_n:
            EXCLUIDAS[f["nome"]] = f.get("url", "")
            continue
        e = next((x for x in ed if (x.get("url_antiga") and norm(x["url_antiga"]) == norm(f.get("url"))) or x.get("nome") == f.get("nome")), None)
        if e and str(e.get("url_nova", "")).startswith("http"):
            f = dict(f, url=e["url_nova"].strip(), tipo="pagina", editada=True)
            f.pop("nota", None)
            EDITADAS[f["nome"]] = f["url"]
        out.append(f)
    return out


def empresas_para_descoberta(lista):
    """Nomes de empresas vistas nas vagas (painel, vagas já vistas e Portal Senior no RS), sem repetir."""
    nomes = {}
    for v in lista:
        if v.get("empresa"):
            nomes.setdefault(sem_acento_min(v["empresa"]), v["empresa"])
    try:
        est = json.loads((RAIZ / "dados" / "vagas_vistas.json").read_text("utf-8"))
        for v in list((est.get("vistas") or {}).values()) + list((est.get("encerradas") or {}).values()):
            if isinstance(v, dict) and v.get("empresa"):
                nomes.setdefault(sem_acento_min(v["empresa"]), v["empresa"])
    except Exception:  # noqa
        pass
    try:
        import plataformas
        for v in plataformas._senior_todas():
            if v.get("uf") == "RS" and v.get("empresa"):
                nomes.setdefault(sem_acento_min(v["empresa"]), v["empresa"])
    except Exception:  # noqa
        pass
    return list(nomes.values())


def main():
    """Modos: plano | coletar | montar (usados pelo GitHub) ou, sem modo, tudo de uma vez."""
    args = sys.argv[1:]
    modo = args[0] if args and args[0] in ("plano", "coletar", "montar") else "tudo"
    carregar_perfil()
    caminho = opcao(args, "--fontes") or (args[0] if modo == "tudo" and args else str(RAIZ / "fontes.json"))
    fontes = json.loads(Path(caminho).read_text("utf-8"))
    fontes = com_extras(fontes)
    fontes = aplicar_decisoes(fontes)
    URLS_TODAS.update(_nu(x.get("url")) for x in fontes if x.get("url"))
    _par = {_nu(x["url"]) for x in carregar_paradas()}
    fontes = [x for x in fontes if not (x.get("tipo") == "pagina" and _nu(x.get("url")) in _par)]      # paradas: aguardam decisão, não são procuradas
    fontes = [x for x in fontes if not x.get("pausada")]      # pausadas (ex.: cobertas pelo Chrome): fora da rodada do robô, continuam no fontes.json
    fontes = [x for x in fontes if "jobrapido" not in (x.get("url", "") + x.get("nome", "")).lower()]  # Jobrapido excluído (pedido do André)
    if modo == "plano":
        lotes = max(1, -(-len(fontes) // int(opcao(args, "--tamanho", "30"))))
        print("lotes=" + json.dumps(list(range(lotes))))
        print(f"total={lotes}")
    elif modo == "coletar":
        lote, total = int(opcao(args, "--lote")), int(opcao(args, "--total"))
        res, vagas, fora = coletar(fontes, [i for i in range(len(fontes)) if i % total == lote])
        saida = opcao(args, "--saida", f"parcial-{lote}.json")
        Path(saida).write_text(json.dumps({"lote": lote, "resultado": res, "vagas": vagas, "fora": fora, "receitas": RECEITAS_NOVAS},
                                          ensure_ascii=False), "utf-8")
        print(f"lote {lote}/{total}: {len(res)} fontes · {len(vagas)} vagas")
    elif modo == "montar":
        pasta = Path(opcao(args, "--entrada", "parciais"))
        montar([json.loads(x.read_text("utf-8")) for x in sorted(pasta.glob("parcial-*.json"))], fontes)
    else:
        res, vagas, fora = coletar(fontes, list(range(len(fontes))))
        montar([{"lote": 0, "resultado": res, "vagas": vagas, "fora": fora}], fontes)


if __name__ == "__main__":
    main()
