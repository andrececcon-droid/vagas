"""APIs OFICIAIS de agregadores de vagas (Adzuna, Jooble, Careerjet). Os sites desses agregadores bloqueiam o IP do GitHub (HTTP 403),
mas as APIs são feitas para isso: com chave gratuita devolvem as vagas em JSON, sem raspar página.
Só roda o que tiver chave cadastrada como segredo do GitHub (Settings > Secrets > Actions):
  ADZUNA_APP_ID + ADZUNA_APP_KEY  (developer.adzuna.com)        JOOBLE_KEY (jooble.org/api/about)        CAREERJET_KEY (careerjet.com.br/partners)
Para não poluir o painel: só cargos do seu perfil, só RS/remoto, no máximo MAX_VAGAS por rodada (cargos de nível Alta primeiro)."""
import os
import re
import html as _html
import time
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
CARGOS = ["gerente financeiro", "gerente administrativo financeiro", "controller", "coordenador financeiro",
          "coordenador administrativo financeiro", "fp&a", "diretor financeiro", "head de finanças", "cfo"]
LOCAIS = ["Porto Alegre", "Rio Grande do Sul"]
MAX_VAGAS = 15


def _limpa(t):
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", str(t or "")))).strip()


def _iso(s):
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(s or ""))
    return m.group(1) if m else None


def adzuna(app_id, app_key, q, onde):
    r = requests.get("https://api.adzuna.com/v1/api/jobs/br/search/1", timeout=25, headers={"User-Agent": UA},
                     params={"app_id": app_id, "app_key": app_key, "results_per_page": 50, "what": q, "where": onde, "max_days_old": 30,
                             "sort_by": "date", "content-type": "application/json"})
    r.raise_for_status()
    for j in r.json().get("results", []):
        yield {"titulo": _limpa(j.get("title")), "empresa": _limpa((j.get("company") or {}).get("display_name")),
               "local": _limpa((j.get("location") or {}).get("display_name")), "url": j.get("redirect_url") or "",
               "data": _iso(j.get("created")), "desc": _limpa(j.get("description")), "salario_min": j.get("salary_min")}


def jooble(chave, q, onde):
    r = requests.post(f"https://jooble.org/api/{chave}", json={"keywords": q, "location": onde, "page": 1}, timeout=25,
                      headers={"User-Agent": UA})
    r.raise_for_status()
    for j in r.json().get("jobs", []):
        yield {"titulo": _limpa(j.get("title")), "empresa": _limpa(j.get("company")), "local": _limpa(j.get("location")), "url": j.get("link") or "",
               "data": _iso(j.get("updated")), "desc": _limpa(j.get("snippet")), "salario_min": None}


def careerjet(chave, q, onde):
    r = requests.get("https://search.api.careerjet.net/v4/query", auth=(chave, ""), timeout=25, headers={"User-Agent": UA},
                     params={"locale_code": "pt_BR", "keywords": q, "location": onde, "page_size": 50, "page": 1, "sort": "date",
                             "user_ip": os.environ.get("CAREERJET_IP", "187.1.1.1"), "user_agent": UA})
    r.raise_for_status()
    for j in r.json().get("jobs", []):
        yield {"titulo": _limpa(j.get("title")), "empresa": _limpa(j.get("company")), "local": _limpa(j.get("locations")), "url": j.get("url") or "",
               "data": _iso(j.get("date")), "desc": _limpa(j.get("description")), "salario_min": None}


def servicos(env=None):
    """Quais APIs têm chave cadastrada: lista de (nome, função que recebe (q, onde))."""
    env = env if env is not None else os.environ
    s = []
    if env.get("ADZUNA_APP_ID") and env.get("ADZUNA_APP_KEY"):
        s.append(("Adzuna", lambda q, o, i=env["ADZUNA_APP_ID"], k=env["ADZUNA_APP_KEY"]: adzuna(i, k, q, o)))
    if env.get("JOOBLE_KEY"):
        s.append(("Jooble", lambda q, o, k=env["JOOBLE_KEY"]: jooble(k, q, o)))
    if env.get("CAREERJET_KEY"):
        s.append(("Careerjet", lambda q, o, k=env["CAREERJET_KEY"]: careerjet(k, q, o)))
    return s


def buscar(h, env=None, pausa=0.4):
    """Devolve (total lido, vagas compatíveis, erro, info, estado) — estado = {serviço: {"lidas": n, "erro": txt|None}}."""
    srv = servicos(env)
    if not srv:
        return 0, [], "falta cadastrar a chave de pelo menos uma API", "", {}
    vistos, brutas, estado = {}, 0, {}
    for nome, fn in srv:
        est = estado.setdefault(nome, {"lidas": 0, "erro": None})
        for q in CARGOS:
            for onde in LOCAIS:
                try:
                    for raw in fn(q, onde):
                        est["lidas"] += 1
                        brutas += 1
                        if raw["url"] and raw["url"] not in vistos:
                            raw["_fonte"] = nome
                            vistos[raw["url"]] = raw
                except Exception as e:  # noqa
                    est["erro"] = est["erro"] or str(e).split("\n")[0][:90]
                time.sleep(pausa)
    ach = {}
    for u, raw in vistos.items():
        n = h["nivel"](raw["titulo"])
        if not n:
            continue
        loc, reg = h["detectar_local"](raw["local"], raw["titulo"])
        if reg not in ("poa", "rs", "remoto"):
            continue
        ach[u] = {"titulo": raw["titulo"], "empresa": raw["empresa"], "url": u, "nivel": n, "data_iso": raw["data"],
                  "data": (raw["data"][8:10] + "/" + raw["data"][5:7] + "/" + raw["data"][:4]) if raw["data"] else None,
                  "local": loc or raw["local"], "regiao": reg, "verificada": True, "descricao": raw["desc"][:1500],
                  "plataforma": "api_" + raw["_fonte"].lower(), "via": raw["_fonte"]}
    lista = sorted(ach.values(), key=lambda v: (0 if v["nivel"] == "Alta" else 1, v.get("data_iso") or ""), reverse=False)
    lista = sorted(lista, key=lambda v: (v["nivel"] != "Alta", -int((v.get("data_iso") or "0000-00-00").replace("-", ""))))[:MAX_VAGAS]
    erros = [f"{k}: {v['erro']}" for k, v in estado.items() if v["erro"]]
    info = " · ".join(f"{k}: {v['lidas']} lidas" for k, v in estado.items())
    todas_falharam = all(v["erro"] and not v["lidas"] for v in estado.values())
    return brutas, lista, ("; ".join(erros) if todas_falharam else None), info + (f" · avisos: {'; '.join(erros)}" if erros and not todas_falharam else ""), estado
