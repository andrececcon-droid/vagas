#!/usr/bin/env python3
"""Robô melhorador (parte 1): mede a busca depois de cada rodada e diz o que melhorar.
Lê docs/index.html (dados da rodada), dados/ e historico-candidaturas.json.
Grava docs/melhoria.json (o painel mostra) e dados/melhoria_hist.json (evolução rodada a rodada).
Não apaga nem exclui nada: só mede e sugere."""
import json, re, sys, datetime, collections, pathlib, unicodedata

RAIZ = pathlib.Path(__file__).resolve().parent
SPAM = ("infojobs", "catho", "vagas.com.br")
ALVOS = {  # cargos que importam e como reconhecer no título
    "Gerente adm-financeiro": r"gerente (administrativo|de finan|financeiro)|gerente adm",
    "Coordenador adm-financeiro": r"coordenador\w* (\(a\) )?(administrativo|financeiro|de finan|de controladoria)|pessoa coordenadora",
    "Controller / Controladoria": r"controller|controladoria",
    "FP&A / planejamento financeiro": r"fp&a|planejamento (financeiro|e orcamento|estrategico)|orcamento",
    "CFO / Diretor financeiro": r"\bcfo\b|diretor\w* (administrativo|financeiro)|head (de|of) finan",
    "Analista pleno/sênior": r"analista .*(pleno|senior|sr|pl)\b|analista (financeiro|de controladoria)",
}
STOP = set("de da do e a o para em com no na dos das um uma ou sr pl jr ii i iii vaga empresa porto alegre rs processo seletivo candidatura retorno confirmacao enviada sua seu obrigado pelo pela".split())


def norm(s):
    s = unicodedata.normalize("NFD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def carregar_dados():
    p = RAIZ / "docs" / "index.html"
    if not p.exists():
        sys.exit("docs/index.html não existe ainda: rode 'Buscar vagas' antes.")
    s = p.read_text(encoding="utf-8", errors="ignore")
    i = s.find("var D=")
    if i < 0:
        sys.exit("não achei os dados dentro do painel")
    d, _ = json.JSONDecoder().raw_decode(s[i + 6:])
    return d


def jload(p, padrao):
    try:
        return json.loads(pathlib.Path(p).read_text(encoding="utf-8"))
    except Exception:
        return padrao


def base_fonte(f):
    return re.split(r"\s[–-]\s", f or "")[0].strip() or "?"


def idade_dias(v, hoje):
    try:
        return (hoje - datetime.date.fromisoformat(v.get("data_iso") or "")).days
    except Exception:
        return None


def termos(titulo):
    return [w for w in re.findall(r"[a-z&]{3,}", norm(titulo)) if w not in STOP]


def main():
    d = carregar_dados()
    hoje = datetime.date.today()
    vagas = d.get("vagas", [])
    fontes = d.get("fontes", [])
    ehspam = lambda v: any(k in (v.get("url") or "") for k in SPAM)
    reais = [v for v in vagas if not ehspam(v)]
    boas = [v for v in reais if (v.get("nota") or 0) >= 80]
    velhas = [v for v in reais if (idade_dias(v, hoje) or 0) > 45]
    sem_emp = [v for v in reais if not (v.get("empresa") or "").strip()]

    # 1) placar por fonte
    por = collections.defaultdict(lambda: {"vagas": 0, "boas": 0, "velhas": 0})
    for v in reais:
        b = por[base_fonte(v.get("fonte"))]
        b["vagas"] += 1
        b["boas"] += (v.get("nota") or 0) >= 80
        b["velhas"] += (idade_dias(v, hoje) or 0) > 45
    placar = sorted(({"fonte": k, **x} for k, x in por.items()), key=lambda r: (-r["boas"], -r["vagas"]))

    # 2) saúde das fontes e o que consertar primeiro
    st = collections.Counter(f.get("status", "?") for f in fontes)
    consertar = [{"nome": f["nome"], "url": f.get("url", ""), "grupo": f.get("grupo", ""), "status": f["status"],
                  "detalhe": (f.get("detalhe") or "")[:160]}
                 for f in fontes if f.get("status", "").startswith(("Falhou", "Não achou a lista"))]
    consertar.sort(key=lambda r: (r["grupo"] != "Favorita", r["grupo"] != "Minhas fontes", r["nome"]))

    # 3) cargos alvo sem nenhuma vaga
    cobertura = {}
    for nome, rx in ALVOS.items():
        achadas = [v for v in reais if re.search(rx, norm(v.get("titulo")))]
        cobertura[nome] = {"vagas": len(achadas), "boas": sum((v.get("nota") or 0) >= 80 for v in achadas)}
    lacunas = [n for n, c in cobertura.items() if c["vagas"] == 0]

    # 4) o que dá retorno: palavras dos títulos das candidaturas que viraram retorno/entrevista
    hc = jload(RAIZ / "historico-candidaturas.json", {}).get("candidaturas", [])
    tot, ret = collections.Counter(), collections.Counter()
    for c in hc:
        ws = set(termos(c.get("titulo")))
        pos = c.get("status") in ("Entrevista", "Retorno", "Oferta")
        for w in ws:
            tot[w] += 1
            ret[w] += pos
    base = (sum(ret.values()) / max(1, sum(tot.values())))
    lift = sorted(({"termo": w, "candidaturas": tot[w], "retornos": ret[w], "taxa": round(ret[w] / tot[w], 2)}
                   for w in tot if tot[w] >= 4 and ret[w] / tot[w] > base * 1.2),
                  key=lambda r: (-r["taxa"], -r["candidaturas"]))[:12]
    empresas_ret = sorted({c.get("empresa") for c in hc if c.get("status") in ("Entrevista", "Oferta") and c.get("empresa")})

    # 5) recomendações em português simples
    rec = []
    if len(vagas) - len(reais):
        rec.append(f"{len(vagas) - len(reais)} das {len(vagas)} vagas da lista vêm de Infojobs/Catho/Vagas.com.br (spam). "
                   "Elas não contam como busca real: só {0} vagas reais hoje.".format(len(reais)))
    if velhas:
        rec.append(f"{len(velhas)} vagas reais têm mais de 45 dias de publicadas; provavelmente já fecharam. "
                   "Na próxima parte o robô passa a rebaixar vaga velha.")
    if sem_emp:
        rec.append(f"{len(sem_emp)} vagas sem nome de empresa (comum em Robert Half e Michael Page): abrir a vaga para ler a empresa.")
    n_f = sum(1 for f in fontes if f.get("status", "").startswith("Falhou"))
    n_l = sum(1 for f in fontes if f.get("status", "").startswith("Não achou a lista"))
    if n_f or n_l:
        rec.append(f"{n_f} fontes falharam e {n_l} ficaram na página inicial de {len(fontes)}: é aqui que a busca mais perde vagas.")
    resg = [f for f in fontes if f.get("resgate")]
    if resg:
        rec.append(f"{len(resg)} fontes que não abriam a lista foram resgatadas hoje (sitemap ou busca na web), por exemplo: "
                   + ", ".join(f["nome"] for f in resg[:3]) + ".")
    if lacunas:
        rec.append("Cargos que você quer e que não apareceram hoje: " + ", ".join(lacunas) + ".")
    if lift:
        rec.append("Palavras de título que mais deram retorno nas suas candidaturas: " + ", ".join(r["termo"] for r in lift[:6]) + ".")

    quando = (d.get("gerado") or datetime.datetime.now().strftime("%d/%m/%Y %H:%M"))
    ponto = {"quando": quando, "vagas": len(vagas), "reais": len(reais), "boas": len(boas),
             "fontes": len(fontes), "fontes_ok": st.get("OK, com vagas compatíveis", 0), "falhou": n_f, "sem_lista": n_l,
             "velhas": len(velhas), "resgatadas": len(resg)}
    hp = RAIZ / "dados" / "melhoria_hist.json"
    hist = jload(hp, [])
    if not hist or hist[-1].get("quando") != quando:
        hist.append(ponto)
    hist = hist[-90:]
    hp.parent.mkdir(exist_ok=True)
    hp.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
    ant = hist[-2] if len(hist) > 1 else None

    out = {"gerado": quando, "agora": ponto, "anterior": ant, "evolucao": hist[-14:],
           "placar_fontes": placar[:25], "status_fontes": dict(st), "consertar": consertar[:40],
           "cobertura_cargos": cobertura, "lacunas": lacunas, "termos_que_deram_retorno": lift,
           "empresas_com_entrevista": empresas_ret, "recomendacoes": rec,
           "velhas": [{"titulo": v["titulo"], "empresa": v.get("empresa", ""), "url": v["url"], "dias": idade_dias(v, hoje)} for v in velhas[:20]]}
    (RAIZ / "docs" / "melhoria.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("Melhorador:", len(reais), "vagas reais,", len(boas), "boas,", len(consertar), "fontes a consertar")
    for r in rec:
        print(" -", r)


if __name__ == "__main__":
    main()
