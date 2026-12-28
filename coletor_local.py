# -*- coding: utf-8 -*-
"""EVOLUÇÃO 2.0.000 · Fase 1 · parte 1: recebe as vagas lidas no PC do André (navegador dele, que o Indeed, o Glassdoor e outros não bloqueiam).

O coletor (extensão do Chrome, parte 2) grava dados/coletor_local.json no repositório:
{"coletado_em": "2026-12-09T11:00:00-03:00", "origem": "extensao-chrome", "vagas": [
   {"url": "...", "titulo": "...", "empresa": "...", "local": "Porto Alegre, RS", "fonte": "Indeed", "descricao": "...", "data_iso": "2026-12-08",
    "salario_max": 9500, "visto_em": "2026-12-09"}]}
Aqui cada vaga passa pelas MESMAS regras do robô (cargo do perfil, local RS/remoto, vaga encerrada) antes de entrar no painel.
O que não passa vira motivo no resumo, que aparece na auditoria."""
import json
import re
from datetime import date, datetime
from pathlib import Path

VALIDADE_DIAS = 5          # vaga não revista pelo coletor há mais que isso sai sozinha (a página pode ter sido encerrada)
MAX_VAGAS = 600            # era 120: com o Chrome mandando 300+ vagas, as compatíveis depois da 120ª sumiam sem aviso
MAX_LIDAS = 1500           # trava de segurança do arquivo (a extensão guarda até 500)
LISTA_RE = re.compile(r"^\s*[\d.]+\s+vagas?\b|^\s*vagas?\s*:|exemplos?\s+de\s+curr[ií]culo|modelos?\s+de\s+curr[ií]culo|perguntas\s+e\s+respostas|^\s*como\s+(?:ser|se\s+tornar)\b", re.I)      # "34 Vagas para…", "Vagas: controladoria…" = página de lista, não é vaga
GENERICO_RE = re.compile(r"[-–]\s*recrutamento\s+aberto\s*$|[-–]\s*(?:porto\s+alegre|poa)\s*[-–]\s*rs\s*$|\bc[óo]d\.?\s*\d+\s*$", re.I)      # anúncio em massa do Adzuna, sem empresa (você já bloqueou dezenas um a um)
MASSA_EMP_RE = re.compile(r"^\s*buscarvagas\b", re.I)
SO_RS_RE = re.compile(r"^\s*(?:rio grande do sul|rs)(?:\s*[,-]\s*(?:brasil|brazil|br))?\s*$", re.I)


def _dias(a, b):
    try:
        return (date.fromisoformat(b) - date.fromisoformat(a)).days
    except Exception:  # noqa
        return 0


def empresa_do_texto(titulo, local, desc):
    """Indeed: quando a extensão não achou a empresa, ela está no texto logo depois do cargo: 'Cargo EMPRESA · 4.3 Porto Alegre, RS'."""
    cidade = (local or "").split(",")[0].strip()
    if len(cidade) < 3 or not titulo:
        return ""
    m = re.search(re.escape(titulo) + r"\s+(.{2,60}?)\s*(?:·\s*\d[.,]\d\s*)?" + re.escape(cidade) + r"\s*,\s*RS\b", desc or "", re.I)
    e = m.group(1).split(" · ")[-1].strip(" ·|-–,") if m else ""
    e = re.sub(r"^" + re.escape(cidade) + r"(?:\s*[-/]\s*RS\b)?\s+", "", e, flags=re.I).strip(" ·|-–,")      # sobra da cidade que vinha no título
    ruim = re.search(r"r\$|\bvagas?\b|sal[aá]rio|candidat|\bbuscar\b|home office|remoto|h[ií]brid|\d{4,}", e, re.I)
    return "" if ruim or len(e) < 2 or len(e.split()) > 8 else e


VALOR = r"R\$\s*(\d{1,3}(?:\.\d{3})+|\d{4,6})(?:,\d{2})?"
FAIXA = VALOR + r"(?:\s*(?:a|até|-|–)\s*(?:R\$\s*)?(\d{1,3}(?:\.\d{3})+|\d{4,6})(?:,\d{2})?)?"


def salario_do_topo(url, local, desc):
    """Salário do cabeçalho do próprio anúncio (não o de 'vagas similares' nem o 'salário médio' da página). Devolve texto ou ''.
    'A partir de R$ X' não conta: é piso, não teto."""
    m = None
    if "indeed." in url:
        cidade = (local or "").split(",")[0].strip()
        if len(cidade) >= 3:
            m = re.search(re.escape(cidade) + r"\s*,\s*RS\s+" + FAIXA + r"\s+por m[eê]s", desc, re.I)
    elif "adzuna." in url:
        m = re.search(r"p[aá]gina de resultados(?:(?!Candidatar-se|R\$).){0,160}?" + FAIXA + r"(?:(?!Candidatar-se|R\$).){0,40}Candidatar-se", desc, re.I)
    if not m:
        return ""
    return "Salário: R$ " + m.group(1) + (" a R$ " + m.group(2) if m.group(2) else "") + " (informado no anúncio). "


def buscar(h, caminho, hoje):
    """h: nivel(titulo), detectar_local(texto, titulo)->(local, regiao), encerrada (regex). Devolve (lidas, vagas, erro, info, resumo)."""
    p = Path(caminho)
    resumo = {"existe": p.exists(), "coletado_em": "", "origem": "", "recebidas": 0, "aceitas": 0, "rejeitadas": {}, "por_fonte": {}, "recusadas": []}
    if not p.exists():
        return 0, [], None, "o coletor do PC ainda não enviou nada", resumo
    try:
        d = json.loads(p.read_text("utf-8"))
    except Exception as e:  # noqa
        return 0, [], f"coletor_local.json ilegível: {str(e)[:60]}", "", resumo
    resumo["coletado_em"] = str(d.get("coletado_em", ""))[:19]
    resumo["origem"] = str(d.get("origem", ""))[:30]
    itens = d.get("vagas") or []
    resumo["recebidas"] = len(itens)
    rej = resumo["rejeitadas"]

    atual = {}

    def nao(motivo):
        rej[motivo] = rej.get(motivo, 0) + 1
        interessa = motivo != "título não é cargo do perfil" or re.search(r"financ|controll|controlad|gerente|coordenador|administrativ|tesour|fp&a|planejamento", atual.get("t", ""), re.I)
        if len(resumo["recusadas"]) < 80 and atual.get("t") and interessa:        # amostra para a auditoria: o André confere se o filtro cortou vaga boa (cargos que nada têm a ver com o perfil não ocupam a amostra)
            resumo["recusadas"].append({"t": atual["t"][:90], "e": atual.get("e", "")[:40], "l": atual.get("l", "")[:40], "f": atual.get("f", "")[:20], "m": motivo[:50]})

    vistos, achadas = set(), []
    for it in itens[:MAX_LIDAS]:
        url = str(it.get("url") or "").strip()
        titulo = re.sub(r"\s+", " ", str(it.get("titulo") or "")).strip()
        if not url.startswith("http") or not titulo:
            nao("sem link direto ou sem título")
            continue
        desc = re.sub(r"\s+", " ", str(it.get("descricao") or "")).strip()
        if not str(it.get("empresa") or "").strip() and "indeed." in url:
            it["empresa"] = empresa_do_texto(titulo, str(it.get("local") or ""), desc)
        atual.clear()
        atual.update({"t": titulo, "e": str(it.get("empresa") or ""), "l": str(it.get("local") or ""), "f": str(it.get("fonte") or "")})
        chave = url.split("#")[0]
        if chave in vistos:
            nao("repetida no envio")
            continue
        vistos.add(chave)
        if hoje and it.get("visto_em") and _dias(str(it["visto_em"])[:10], hoje) > VALIDADE_DIAS:
            nao(f"não revista há mais de {VALIDADE_DIAS} dias")
            continue
        if h["encerrada"].search((titulo + " " + desc)[:60000]):
            nao("vaga encerrada")
            continue
        if LISTA_RE.search(titulo):
            nao("página de lista, não é vaga")
            continue
        emp0 = str(it.get("empresa") or "").strip()
        if GENERICO_RE.search(titulo) and not emp0:
            nao("anúncio genérico sem empresa (Recrutamento Aberto)")
            continue
        if MASSA_EMP_RE.match(emp0):
            nao("anúncio em massa de consultoria (BuscarVagas)")
            continue
        n = None if re.match(r"\s*aux\b\.?", titulo, re.I) else h["nivel"](titulo)      # "Aux. Administrativo" = Auxiliar
        if not n:
            nao("título não é cargo do perfil")
            continue
        loc, reg = h["detectar_local"]((str(it.get("local") or "") + " " + desc[:3500]), titulo)
        if reg == "?" and SO_RS_RE.match(str(it.get("local") or "")):
            loc, reg = "Rio Grande do Sul", "rs"          # o anúncio só diz o estado: entra com a regra de salário do interior
        if reg == "?":          # o Local veio vazio: vale o que o título ("Vaga em Porto Alegre | Robert Half") ou o nome da fonte ("Michael Page – Rio Grande do Sul") já dizem
            l2, r2 = h["detectar_local"](titulo + " " + str(it.get("fonte") or ""))
            if r2 in ("poa", "rs", "remoto"):
                loc, reg = l2, r2
            elif re.search(r"\bpoa\b", titulo + " " + str(it.get("fonte") or ""), re.I):
                loc, reg = "Porto Alegre", "poa"
            elif re.search(r"rio grande do sul|\bRS\b", str(it.get("fonte") or ""), re.I):
                loc, reg = "Rio Grande do Sul", "rs"
        if reg in ("poa", "rs") and h["detectar_local"](str(it.get("local") or ""))[1] == "fora":
            reg = "fora"          # o campo Local diz outro estado; "Porto Alegre" só aparecia no rodapé do site
        if reg not in ("poa", "rs", "remoto"):
            nao("fora do RS ou local não informado")
            continue
        di = str(it.get("data_iso") or "")[:10]
        v = {"titulo": titulo[:140], "empresa": str(it.get("empresa") or "")[:80], "url": url, "nivel": n,
             "data_iso": di or None, "data": (di[8:10] + "/" + di[5:7] + "/" + di[:4]) if len(di) == 10 else None,
             "verificada": True, "descricao": (salario_do_topo(url, str(it.get("local") or ""), desc) + desc)[:1500], "plataforma": "coletor_local", "local": loc, "regiao": reg,
             "via": "PC do André · " + (str(it.get("fonte") or "navegador")[:30])}
        try:
            if it.get("salario_max"):
                v["salario_max"] = int(float(it["salario_max"]))
        except Exception:  # noqa
            pass
        achadas.append(v)
        f = str(it.get("fonte") or "navegador")[:30]
        resumo["por_fonte"][f] = resumo["por_fonte"].get(f, 0) + 1
    cortadas = max(0, len(achadas) - MAX_VAGAS) + max(0, len(itens) - MAX_LIDAS)
    if cortadas > 0:                                       # nunca mais cortar em silêncio: o corte aparece na auditoria
        rej["CORTADAS por limite de quantidade"] = cortadas
    achadas = achadas[:MAX_VAGAS]
    resumo["aceitas"] = len(achadas)
    info = f"{resumo['recebidas']} vagas enviadas pelo PC em {resumo['coletado_em'] or '?'} · {len(achadas)} compatível(is) do RS/remoto"
    return resumo["recebidas"], achadas, None, info, resumo
