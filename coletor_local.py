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
MAX_VAGAS = 120


def _dias(a, b):
    try:
        return (date.fromisoformat(b) - date.fromisoformat(a)).days
    except Exception:  # noqa
        return 0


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
        if len(resumo["recusadas"]) < 80 and atual.get("t"):        # amostra para a auditoria: o André confere se o filtro cortou vaga boa
            resumo["recusadas"].append({"t": atual["t"][:90], "e": atual.get("e", "")[:40], "l": atual.get("l", "")[:40], "f": atual.get("f", "")[:20], "m": motivo[:50]})

    vistos, achadas = set(), []
    for it in itens[:400]:
        url = str(it.get("url") or "").strip()
        titulo = re.sub(r"\s+", " ", str(it.get("titulo") or "")).strip()
        if not url.startswith("http") or not titulo:
            nao("sem link direto ou sem título")
            continue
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
        desc = re.sub(r"\s+", " ", str(it.get("descricao") or "")).strip()
        if h["encerrada"].search((titulo + " " + desc)[:60000]):
            nao("vaga encerrada")
            continue
        n = h["nivel"](titulo)
        if not n:
            nao("título não é cargo do perfil")
            continue
        loc, reg = h["detectar_local"]((str(it.get("local") or "") + " " + desc[:3500]), titulo)
        if reg not in ("poa", "rs", "remoto"):
            nao("fora do RS ou local não informado")
            continue
        di = str(it.get("data_iso") or "")[:10]
        v = {"titulo": titulo[:140], "empresa": str(it.get("empresa") or "")[:80], "url": url, "nivel": n,
             "data_iso": di or None, "data": (di[8:10] + "/" + di[5:7] + "/" + di[:4]) if len(di) == 10 else None,
             "verificada": True, "descricao": desc[:1500], "plataforma": "coletor_local", "local": loc, "regiao": reg,
             "via": "PC do André · " + (str(it.get("fonte") or "navegador")[:30])}
        try:
            if it.get("salario_max"):
                v["salario_max"] = int(float(it["salario_max"]))
        except Exception:  # noqa
            pass
        achadas.append(v)
        f = str(it.get("fonte") or "navegador")[:30]
        resumo["por_fonte"][f] = resumo["por_fonte"].get(f, 0) + 1
    achadas = achadas[:MAX_VAGAS]
    resumo["aceitas"] = len(achadas)
    info = f"{resumo['recebidas']} vagas enviadas pelo PC em {resumo['coletado_em'] or '?'} · {len(achadas)} compatível(is) do RS/remoto"
    return resumo["recebidas"], achadas, None, info, resumo
