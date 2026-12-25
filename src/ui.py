from __future__ import annotations

import base64
import html
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from .metrics import (
    KPIs,
    _dedupe_max_version_per_day,
    _latest_snapshot_as_of,
    _version_key,
    is_pilot,
)

# ---------------------------------------------------------------------------
# Identidade Novacap — tokens iguais aos do Monitoramento de Frota.
# O CSS (static/styles.css) consome os mesmos tokens via variáveis CSS
# injetadas por inject_styles(); os gráficos Plotly leem daqui.
# ---------------------------------------------------------------------------

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
LOGO_MARK = STATIC_DIR / "novacap-boneco-branco.png"
LOGO_WORDMARK = STATIC_DIR / "novacap-letras-branco.png"

FONT_UI = "Barlow, system-ui, sans-serif"
FONT_NUMBER = "Barlow Condensed, Barlow, sans-serif"
FONT_MONO = "IBM Plex Mono, ui-monospace, monospace"

HEADER_BG = "#293046"
HEADER_TEXT = "#ECEEF2"
SOURCE_OK = "#58D19B"
SOURCE_CRITICAL = "#F05A5A"
SOURCE_WARNING = "#E8A33D"

THEMES: Dict[str, Dict[str, str]] = {
    "dark": {
        "page": "#141D2B",
        "surface": "#1B2433",
        "track": "#222B3B",
        "border": "#2A3446",
        "control": "#3A4459",
        "text": "#ECEEF2",
        "text-2": "#C3C9D5",
        "caption": "#B7BFCC",
        "muted": "#8E98A9",
        "value": "#ECEEF2",
        "segment-active": "#2A3446",
        "warn": "#E8A33D",
        "warn-text": "#E8A33D",
        "warn-border": "#2A3446",
        "version-target-text": "#58D19B",
        "row-hover": "#222B3B",
        "critical": "#F05A5A",
        "version-target": "#58D19B",
        "version-previous": "#7C93C3",
        "version-older": "#56607A",
        "version-pilot": "#E0C3FD",
        "version-pilot-2": "#B1F6FB",
        "version-none": "#3A4459",
    },
    "light": {
        "page": "#F3F4F7",
        "surface": "#FFFFFF",
        "track": "#E3E6EC",
        "border": "#DDE1E8",
        "control": "#C9CED8",
        "text": "#1A1D24",
        "text-2": "#3A3E48",
        "caption": "#4A4F5C",
        "muted": "#6E7483",
        "value": "#2B3245",
        "segment-active": "#E3E6EC",
        "warn": "#B7791F",
        "warn-text": "#8F5E12",
        "warn-border": "#E8C98E",
        "version-target-text": "#177A4C",
        "row-hover": "#F3F4F7",
        "critical": "#F05A5A",
        "version-target": "#1F9D63",
        "version-previous": "#5B74A8",
        "version-older": "#A3ABBA",
        "version-pilot": "#73456E",
        "version-pilot-2": "#157A82",
        "version-none": "#C9CED8",
    },
}

ALL_VERSIONS_OPTION = "Todas as versões"  # valor esperado por filter_inventory

STATUS_FILTERS: List[Tuple[str, str]] = [
    ("todos", "Todos"),
    ("atualizado", "Atualizados"),
    ("pendente", "Pendentes"),
    ("piloto", "Piloto"),
    ("nunca", "Nunca reportou"),
    ("offline", "Offline"),
    ("substituido", "Substituídos"),
]

_STATUS_BASE = {
    "atualizado": "ATUALIZADO",
    "pendente": "PENDENTE",
    "piloto": "PILOTO",
    "nunca": "NUNCA REPORTOU",
    "substituido": "SUBSTITUÍDO",
}

_esc = html.escape


# ---------------------------------------------------------------------------
# Tema e estilos
# ---------------------------------------------------------------------------


def theme_mode() -> str:
    """'dark' ou 'light', conforme o tema ativo no Streamlit (padrão: escuro)."""
    try:
        mode = st.context.theme.type  # Streamlit >= 1.46
    except Exception:
        mode = None
    return mode if mode in THEMES else "dark"


def inject_styles() -> None:
    """Injeta static/styles.css + os tokens de cor como variáveis CSS.

    O CSS vem primeiro: o @import das fontes só vale como primeira regra.
    Os tokens ficam no .stApp e no container do st.dialog (cujo portal vive
    fora do .stApp, como filho direto do body). O .stApp recebe duas camadas:
    valores do modo detectado no servidor (st.context.theme) e, onde houver
    suporte, light-dark(), que segue o color-scheme que o próprio Streamlit
    aplica — a troca de tema pelo menu reflete na hora, sem rerun. O dialogo
    recebe só a camada literal: fora do .stApp o light-dark() resolveria pelo
    color-scheme do body (claro), e não pelo tema do painel.
    """
    mode = THEMES[theme_mode()]
    dark, light = THEMES["dark"], THEMES["light"]
    plain = ";".join(f"--{k}:{v}" for k, v in mode.items())
    adaptive = ";".join(f"--{k}:light-dark({light[k]},{dark[k]})" for k in dark)
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    st.markdown(
        f"<style>{css}\n.stApp,[data-testid=stDialog]{{{plain}}}\n"
        f"@supports (color: light-dark(#000, #fff)) {{ .stApp{{{adaptive}}} }}</style>",
        unsafe_allow_html=True,
    )


@lru_cache(maxsize=None)
def _data_uri(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def page_icon() -> str:
    """Caminho do boneco Novacap para o page_icon do st.set_page_config."""
    return str(LOGO_MARK)


# ---------------------------------------------------------------------------
# Cores das versões — atribuição por papel, não por índice
# ---------------------------------------------------------------------------


ROLE_TARGET = "version-target"
ROLE_PREVIOUS = "version-previous"
ROLE_OLDER = "version-older"
ROLE_PILOT = "version-pilot"
# Um tom por piloto: pilotos simultâneos têm finalidades diferentes (ex.:
# biometria x cartão) e não podem se confundir no gráfico. Valores dos tokens
# color-pilot-1 (lilás) e color-pilot-2 (ciano) do DS Novacap, medidos para
# não se confundir com as cores de estado/versão nem para daltônicos — a nota
# de cada token no DS traz os números. Um 3º piloto simultâneo repete o 1º
# tom (a legenda com o nome desfaz a ambiguidade).
PILOT_ROLES = (ROLE_PILOT, "version-pilot-2")


def version_colors(target_build: str, versions: Iterable[Optional[str]]) -> Dict[str, str]:
    """Mapeia versão -> papel: alvo (verde), pilotos (lilás/ciano), anterior (azul), demais (cinza).

    Piloto é toda versão acima da alvo (is_pilot) — inclui sobras de um
    rollback, em que a alvo deixa de ser a mais alta. Cada piloto ganha um
    tom de PILOT_ROLES, do mais novo para o mais antigo. "Anterior" é a
    primeira versão abaixo da alvo, em ordem decrescente.
    O valor é o nome do token; no HTML vira var(--token), que acompanha o
    modo claro/escuro.
    """
    unique = sorted(
        {v for v in versions if v and v != "—"}, key=_version_key, reverse=True
    )
    colors: Dict[str, str] = {}
    if target_build:
        colors[target_build] = ROLE_TARGET
    previous_assigned = False
    pilots = 0
    for v in unique:
        if v == target_build:
            continue
        if is_pilot(v, target_build):
            colors[v] = PILOT_ROLES[pilots % len(PILOT_ROLES)]
            pilots += 1
        elif not previous_assigned:
            colors[v] = ROLE_PREVIOUS
            previous_assigned = True
        else:
            colors[v] = ROLE_OLDER
    return colors


def _role(colors: Dict[str, str], version: Optional[str]) -> str:
    return colors.get(version or "", ROLE_OLDER)


def _color(colors: Dict[str, str], version: Optional[str]) -> str:
    """Cor CSS da versão (variável que segue o tema)."""
    return f"var(--{_role(colors, version)})"


def _color_hex(colors: Dict[str, str], version: Optional[str]) -> str:
    """Cor literal da versão no modo atual (para o Plotly)."""
    return THEMES[theme_mode()][_role(colors, version)]


def _ordered_for_display(versions: Iterable[str], target_build: str) -> List[str]:
    """Alvo primeiro, depois as demais em ordem decrescente (_version_key)."""
    rest = sorted({v for v in versions if v != target_build}, key=_version_key, reverse=True)
    return ([target_build] if target_build in set(versions) else []) + rest


def _short(version: str) -> str:
    return version[2:] if version.upper().startswith("V.") else version


def _pct_br(value: float) -> str:
    return f"{value:.1f}".replace(".", ",") + "%"


def _plural(n: int, singular: str, plural: str) -> str:
    return singular if abs(n) == 1 else plural


# ---------------------------------------------------------------------------
# Cabeçalho de marca + selos das fontes de dados
# ---------------------------------------------------------------------------


@dataclass
class SourceStatus:
    name: str
    ok: bool
    detail: str
    critical: bool = False  # True: indisponível em vermelho (fonte principal)


def bigquery_source(
    ok: bool, reference_date: Optional[date], fetched_at: Optional[datetime]
) -> SourceStatus:
    if ok and reference_date is not None and fetched_at is not None:
        detail = f"ref. {reference_date:%d/%m} · consulta {fetched_at:%H:%M}"
    elif ok and fetched_at is not None:
        detail = f"sem registros · consulta {fetched_at:%H:%M}"
    else:
        detail = "consulta falhou"
    return SourceStatus("BigQuery SMTR", ok, detail, critical=True)


def fleet_source(ok: bool, fetched_at: Optional[datetime]) -> SourceStatus:
    # A API da frota é consultada no mesmo ciclo do BigQuery (mesma TTL de
    # 24h, limpas juntas pelo botão Atualizar); o horário exibido é o do ciclo.
    if ok and fetched_at is not None:
        detail = f"{fetched_at:%d/%m %H:%M}"
    elif ok:
        detail = "consultada"
    else:
        detail = "sem marcador de offline"
    return SourceStatus("API da frota", ok, detail)


def mapping_source(ok: bool, roster_size: int) -> SourceStatus:
    if ok:
        detail = f"{roster_size} {_plural(roster_size, 'validador', 'validadores')}"
    else:
        detail = "só dados do BigQuery"
    return SourceStatus("Mapeamento", ok, detail)


def render_header(sources: Optional[List[SourceStatus]] = None) -> None:
    sources_html = ""
    if sources:
        items = []
        for s in sources:
            if s.ok:
                tone, state = "ok", "Operacional"
                # Só no celular (CSS): nome sem o estado, que o ponto verde já diz.
                short = f'<span class="source__short" aria-hidden="true">{_esc(s.name)}</span>'
            else:
                short = ""
                tone = "critical" if s.critical else "warning"
                state = "Indisponível"
            items.append(
                '<div class="source">'
                f'<span class="source__dot source__dot--{tone}"></span>'
                '<div class="source__text">'
                f'<span class="source__name">{_esc(s.name)} · {state}</span>'
                f"{short}"
                f'<span class="source__detail">{_esc(s.detail)}</span>'
                "</div></div>"
            )
        sources_html = f'<div class="brandbar__sources">{"".join(items)}</div>'

    html_ = (
        '<div class="brandbar">'
        '<div class="brandbar__brand">'
        f'<img class="brandbar__mark" src="{_data_uri(LOGO_MARK)}" alt="Boneco Novacap">'
        f'<img class="brandbar__wordmark" src="{_data_uri(LOGO_WORDMARK)}" alt="NOVACAP">'
        "</div>"
        '<div class="brandbar__divider"></div>'
        '<div class="brandbar__titles">'
        '<span class="brandbar__title">Rollout de Validadores</span>'
        '<span class="brandbar__subtitle">Versões operacionais · consulta 1×/dia, '
        "updates ocorrem na madrugada</span>"
        "</div>"
        f"{sources_html}"
        "</div>"
    )
    st.markdown(html_, unsafe_allow_html=True)


def render_notice(title: str, body: str = "", tone: str = "warning") -> None:
    """Aviso neutro com ponto colorido (substitui o st.warning amarelo)."""
    body_html = f" {_esc(body)}" if body else ""
    st.markdown(
        f'<div class="notice notice--{tone}"><span class="notice__dot"></span>'
        f"<span><strong>{_esc(title)}</strong>{body_html}</span></div>",
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# Manchete de adoção + indicadores
# ---------------------------------------------------------------------------


def known_version_counts(
    state: Optional[Dict[str, dict]], today_status: pd.DataFrame
) -> Dict[str, int]:
    """Validadores por versão sobre o mesmo universo de compute_kpis.

    Com memória de última versão conhecida, conta o estado (mesmo denominador
    da adoção); sem ela, cai no snapshot da janela (build_today_status).
    """
    if state is not None:
        counts: Dict[str, int] = {}
        for rec in state.values():
            v = rec.get("versao_app")
            if v:
                counts[v] = counts.get(v, 0) + 1
        return counts
    return {
        str(r.versao_app): int(r.validadores) for r in today_status.itertuples()
    }


def never_reported_count(inventory: pd.DataFrame) -> int:
    # Pelo status, não pela build "—": mapeado que nunca reportou num veículo
    # que já tem outros 2 reportando é SUBSTITUÍDO (planilha desatualizada).
    return int((_status_base(inventory) == _STATUS_BASE["nunca"]).sum())


def _version_tag(version: str, target: str, pilot_labels: Dict[str, str]) -> str:
    """Texto entre a versão e a contagem na legenda: "alvo · ", "piloto <nome> · " ou "· "."""
    if version == target:
        return "alvo · "
    if is_pilot(version, target):
        return ("piloto " + pilot_labels.get(version, "")).strip() + " · "
    return "· "


def last_night_upgrades(df: pd.DataFrame, target_build: str) -> Optional[int]:
    """Validadores que passaram para a build alvo entre os dois últimos dias.

    Compara o snapshot as-of de cada validador no penúltimo e no último dia
    da janela e conta só as transições "outra versão -> alvo". Validador que
    aparece pela primeira vez já na alvo não conta (não se sabe quando
    atualizou), e entradas/saídas da janela não geram falsos +1/-1.
    """
    if not target_build or df.empty:
        return None
    dates = sorted(df["data"].unique())
    if len(dates) < 2:
        return None
    before = _latest_snapshot_as_of(df, dates[-2]).set_index("id_validador")["versao_app"]
    after = _latest_snapshot_as_of(df, dates[-1]).set_index("id_validador")["versao_app"]
    common = before.index.intersection(after.index)
    return int(((before[common] != target_build) & (after[common] == target_build)).sum())


def render_overview(
    kpis: KPIs,
    counts: Dict[str, int],
    colors: Dict[str, str],
    never_reported: int,
    delta: Optional[int],
    pilot_labels: Optional[Dict[str, str]] = None,
) -> None:
    target = kpis.target_build
    total = kpis.total_conhecido
    ordered = _ordered_for_display(list(counts), target)
    pilot_labels = pilot_labels or {}

    if delta is None:
        second_line = "com versão conhecida"
    elif delta == 0:
        second_line = "Última madrugada: sem atualizações"
    else:
        second_line = (
            f"Última madrugada: +{delta} "
            f"{_plural(delta, 'validador', 'validadores')}"
        )

    parts = "".join(
        f'<div class="segbar__part" style="flex:{counts[v]};background:{_color(colors, v)}"></div>'
        for v in ordered
        if counts.get(v, 0) > 0
    )
    legend = "".join(
        '<span class="legend-item">'
        f'<span class="legend-item__swatch" style="background:{_color(colors, v)}"></span>'
        f'<span class="mono">{_esc(_short(v))}</span>'
        f"{_esc(_version_tag(v, target, pilot_labels))}{counts[v]}"
        "</span>"
        for v in ordered
    )
    if never_reported:
        legend += (
            '<span class="adoption__never">'
            f"+ {never_reported} "
            f"{_plural(never_reported, 'validador mapeado que nunca reportou', 'validadores mapeados que nunca reportaram')}"
            "</span>"
        )

    pill = (
        '<span class="pill">'
        f'<span class="pill__swatch" style="background:{_color(colors, target)}"></span>'
        f"{_esc(target or '—')}</span>"
    )
    adoption = (
        '<div class="card adoption">'
        '<div class="adoption__head">'
        '<span class="adoption__label">Adoção da build alvo</span>'
        f"{pill}</div>"
        '<div class="adoption__main">'
        f'<span class="adoption__value">{_pct_br(kpis.adocao_alvo_pct)}</span>'
        '<span class="adoption__detail">'
        f"<strong>{kpis.meta_atingida} de {total}</strong> validadores"
        f"{' fora de piloto' if kpis.em_piloto else ''}<br>{second_line}"
        "</span></div>"
        f'<div class="segbar">{parts}</div>'
        f'<div class="adoption__legend">{legend}</div>'
        "</div>"
    )

    indicators = [
        ("Frota operante", "Veículos que reportaram na janela de 3 dias", kpis.frota_operante),
        (
            "Pendentes de atualização",
            "Com versão conhecida abaixo da alvo",
            max(total - kpis.meta_atingida, 0),
        ),
        ("Versões ativas", "Na última versão conhecida de cada validador", kpis.variedade),
    ]
    indicators_html = "".join(
        '<div class="card indicator">'
        '<div class="indicator__text">'
        f'<span class="indicator__label">{label}</span>'
        f'<span class="indicator__desc">{desc}</span>'
        "</div>"
        f'<span class="indicator__value">{value}</span>'
        "</div>"
        for label, desc, value in indicators
    )
    st.markdown(
        f'<div class="overview">{adoption}<div class="indicators">{indicators_html}</div></div>',
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# Gráficos
# ---------------------------------------------------------------------------


def _card_head(title: str, meta: str) -> str:
    return (
        '<div class="card__head">'
        f'<span class="card__title">{_esc(title)}</span>'
        f'<span class="card__meta">{_esc(meta)}</span>'
        "</div>"
    )


def render_history_card(
    history: pd.DataFrame, target_build: str, colors: Dict[str, str]
) -> None:
    """Histórico do rollout: barras empilhadas por dia, alvo na base."""
    tokens = THEMES[theme_mode()]
    head = _card_head("Histórico do rollout", "Últimos 3 dias · % na build alvo")
    with st.container(key="card_history"):
        if history.empty:
            st.markdown(
                head + '<div class="empty">Sem histórico na janela consultada.</div>',
                unsafe_allow_html=True,
            )
            return

        pivot = (
            history.pivot_table(
                index="data", columns="versao_app", values="validadores", aggfunc="sum"
            )
            .sort_index()
            .fillna(0)
        )
        labels = [pd.Timestamp(d).strftime("%d/%m") for d in pivot.index]
        stack = _ordered_for_display(list(pivot.columns), target_build)

        # O Plotly precisa de cores literais; o CSS abaixo as reaponta para os
        # tokens, para que a troca de tema pelo menu reflita sem rerun.
        overrides = "".join(
            f".st-key-card_history .barlayer .trace:nth-child({i}) .point path"
            f"{{fill:{_color(colors, v)} !important}}"
            for i, v in enumerate(stack, start=1)
        )
        st.markdown(f"<style>{overrides}</style>{head}", unsafe_allow_html=True)

        fig = go.Figure()
        for v in stack:  # primeiro trace = base da pilha
            fig.add_trace(
                go.Bar(
                    x=labels,
                    y=pivot[v].tolist(),
                    name=v,
                    width=0.5,
                    marker=dict(color=_color_hex(colors, v), line=dict(width=0)),
                    hovertemplate=f"{_esc(v)} · %{{x}} · %{{y:.0f}} validadores<extra></extra>",
                )
            )

        totals = pivot.sum(axis=1)
        on_target = pivot[target_build] if target_build in pivot.columns else totals * 0
        # Mesmo denominador da manchete: pilotos ficam fora do %.
        pilots = [v for v in pivot.columns if is_pilot(v, target_build)]
        base = totals - pivot[pilots].sum(axis=1) if pilots else totals
        annotations = [
            dict(
                x=label,
                y=float(total),
                text=f"<b>{_pct_br(float(hit) / float(den) * 100.0) if den else '—'}</b>",
                showarrow=False,
                yanchor="bottom",
                yshift=6,
                font=dict(family=FONT_NUMBER, size=20, color=tokens["text"]),
            )
            for label, total, den, hit in zip(
                labels, totals.tolist(), base.tolist(), on_target.tolist()
            )
        ]
        y_max = float(totals.max()) if len(totals) else 1.0

        fig.update_layout(
            height=300,
            barmode="stack",
            bargap=0.45,
            showlegend=False,
            margin=dict(l=8, r=8, t=36, b=8),
            plot_bgcolor="rgba(0,0,0,0)",
            paper_bgcolor="rgba(0,0,0,0)",
            font=dict(family=FONT_UI, size=12, color=tokens["text"]),
            hoverlabel=dict(
                bgcolor=HEADER_BG,
                bordercolor=HEADER_BG,
                font=dict(family=FONT_MONO, size=11, color=HEADER_TEXT),
            ),
            annotations=annotations,
            xaxis=dict(
                type="category",
                showgrid=False,
                showline=False,
                zeroline=False,
                ticks="",
                tickfont=dict(family=FONT_MONO, size=11, color=tokens["caption"]),
                fixedrange=True,
            ),
            yaxis=dict(
                visible=False,
                range=[0, y_max * 1.16 if y_max else 1],
                fixedrange=True,
            ),
        )
        st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})


def render_distribution_card(
    counts: Dict[str, int],
    target_build: str,
    colors: Dict[str, str],
    reference: date,
    pilot_labels: Optional[Dict[str, str]] = None,
    forced_target: bool = False,
    min_share: float = 0.10,
) -> None:
    """Distribuição por versão sobre o último estado conhecido de cada validador.

    Recebe as mesmas contagens da manchete (known_version_counts), para que
    validadores offline há mais de 3 dias entrem com a versão lembrada, como
    o rodapé do card afirma. As barras somam todos os validadores conhecidos,
    pilotos incluídos; o "N de M" da manchete os deixa de fora.
    """
    pilot_labels = pilot_labels or {}
    total = sum(counts.values())
    rows = []
    pilots: List[str] = []
    for v in _ordered_for_display(list(counts), target_build):
        n = counts[v]
        pct = (n / total * 100.0) if total else 0.0
        color = _color(colors, v)
        title = ""
        if is_pilot(v, target_build):
            label = pilot_labels.get(v, "")
            pilots.append(f"{_short(v)} ({label})" if label else _short(v))
            title = f' title="{_esc(("Piloto " + label).strip())}"'
        rows.append(
            f'<span class="dist__version"{title}>'
            f'<span class="swatch" style="background:{color}"></span>{_esc(_short(v))}</span>'
            '<div class="dist__track">'
            f'<div class="dist__fill" style="width:{pct:.2f}%;background:{color}"></div></div>'
            f'<span class="dist__count">{n}</span>'
            f'<span class="dist__pct">{_pct_br(pct)}</span>'
        )
    body = (
        f'<div class="dist__grid">{"".join(rows)}</div>'
        if rows
        else '<div class="empty">Nenhuma versão reportada na janela.</div>'
    )
    if forced_target:
        target_note = "Build alvo definida nos secrets ([rollout].build_alvo)."
    else:
        target_note = (
            "Build alvo detectada automaticamente: a versão mais alta com pelo menos "
            f"{min_share * 100:.0f}% dos validadores no dia mais recente."
        )
    foot = [target_note]
    if pilots:
        foot.append(
            f"{_plural(len(pilots), 'Piloto', 'Pilotos')} (acima da alvo, fora da adoção): "
            + ", ".join(pilots)
            + "."
        )
    foot.append(
        "Validadores offline contam com a última versão conhecida (versão não muda sem energia)."
    )
    st.markdown(
        '<div class="card dist">'
        + _card_head("Distribuição por versão", f"Último estado conhecido · {reference:%d/%m/%Y}")
        + body
        + '<div class="card__foot">'
        + "".join(f"<span>{_esc(line)}</span>" for line in foot)
        + "</div></div>",
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# Inventário
# ---------------------------------------------------------------------------


def _status_base(inventory: pd.DataFrame) -> pd.Series:
    return inventory["status_final"].str.split(" · ").str[0]


def _is_offline(inventory: pd.DataFrame) -> pd.Series:
    return inventory["status_final"].str.contains("· OFFLINE", regex=False)


def _is_replaced(inventory: pd.DataFrame) -> pd.Series:
    return _status_base(inventory) == _STATUS_BASE["substituido"]


def status_counts(inventory: pd.DataFrame) -> Dict[str, int]:
    """Contagens do filtro de status, sobre o inventário completo.

    "Todos" é a frota atual: substituídos (serial que saiu do veículo) só
    aparecem no filtro próprio, para o carro não mostrar 3 validadores.
    """
    base = _status_base(inventory)
    counts = {key: int((base == value).sum()) for key, value in _STATUS_BASE.items()}
    counts["todos"] = len(inventory) - counts["substituido"]
    counts["offline"] = int(_is_offline(inventory).sum())
    return counts


def filter_by_status(inventory: pd.DataFrame, status: Optional[str]) -> pd.DataFrame:
    """Offline é transversal: filtra quem tem o sufixo · OFFLINE."""
    if not status or status == "todos":
        return inventory[~_is_replaced(inventory)]
    if status == "offline":
        return inventory[_is_offline(inventory)]
    return inventory[_status_base(inventory) == _STATUS_BASE[status]]


def render_inventory_filters(
    counts: Dict[str, int], versions: List[str]
) -> Tuple[str, str, str, bool]:
    """Barra do inventário: título, status, versão, busca e tela cheia.

    Retorna também se o botão de tela cheia foi clicado — quem chama decide
    o que fazer (abrir o dialogo depois de filtrar o inventário).
    """
    labels = dict(STATUS_FILTERS)
    title_col, status_col, version_col, search_col, fullscreen_col = st.columns(
        [0.8, 4.2, 1.5, 1.9, 0.0001], vertical_alignment="center", gap="small"
    )
    with title_col:
        st.markdown('<span class="card__title">Inventário</span>', unsafe_allow_html=True)
    with status_col:
        status = st.segmented_control(
            "Status",
            options=[key for key, _ in STATUS_FILTERS],
            format_func=lambda key: f"{labels[key]} · {counts.get(key, 0)}",
            default="todos",
            key="status_filter",
            label_visibility="collapsed",
        )
    with version_col:
        version = st.selectbox(
            "Versão",
            [ALL_VERSIONS_OPTION] + versions,
            format_func=lambda v: "Versão: todas" if v == ALL_VERSIONS_OPTION else f"Versão: {v}",
            key="version_filter",
            label_visibility="collapsed",
        )
    with search_col:
        search = st.text_input(
            "Buscar",
            placeholder="Buscar ônibus ou serial…",
            key="search",
            label_visibility="collapsed",
        )
    with fullscreen_col:
        fullscreen = st.button(
            "Tela cheia",
            key="inventory_fullscreen",
            icon=":material/fullscreen:",
            help="Ver todas as linhas do inventário em uma janela em tela cheia",
        )
    return status or "todos", version, search, bool(fullscreen)


def _daily_versions(df: pd.DataFrame) -> Dict[str, Dict[date, str]]:
    """Versão reportada por validador em cada dia da janela.

    Mesma regra de build_inventory_table: no mesmo dia vale a versão mais
    alta, agregando só por id_validador (troca de veículo não perde dias).
    """
    deduped = _dedupe_max_version_per_day(df)
    return {
        str(val): (
            grp.assign(_vk=grp["versao_app"].apply(_version_key))
            .sort_values("_vk")
            .set_index("data")["versao_app"]
            .to_dict()
        )
        for val, grp in deduped.groupby("id_validador")
    }


def _activity_blocks(
    per_day: Dict[date, str], days: List[date], colors: Dict[str, str]
) -> str:
    blocks = []
    for d in days:
        version = per_day.get(d)
        if version:
            label = _esc(f"{d:%d/%m}: {version}")
            blocks.append(
                f'<span class="block" role="img" aria-label="{label}" title="{label}" '
                f'style="background:{_color(colors, version)}"></span>'
            )
        else:
            label = f"{d:%d/%m}: não reportou"
            blocks.append(
                f'<span class="block block--empty" role="img" aria-label="{label}" '
                f'title="{label}"></span>'
            )
    return "".join(blocks)


def _status_html(status: str, dot_color: str = "", note: str = "") -> str:
    """Status com ponto colorido; `dot_color`/`note` distinguem cada piloto."""
    base, *extra = status.split(" · ")
    label, tone = {
        "ATUALIZADO": ("Atualizado", "target"),
        "PENDENTE": ("Pendente", "previous"),
        "PILOTO": ("Piloto", "pilot"),
        "NUNCA REPORTOU": ("Nunca reportou", "never"),
        "SUBSTITUÍDO": ("Substituído", "replaced"),
    }.get(base, (base.capitalize(), "never"))
    flag = (
        f'<span class="status__flag"> · {_esc(" · ".join(e.capitalize() for e in extra))}</span>'
        if extra
        else ""
    )
    dot_style = f' style="background:{dot_color}"' if dot_color else ""
    note_html = f'<span class="status__note"> · {_esc(note)}</span>' if note else ""
    return (
        f'<span class="status status--{tone}"><span class="status__dot"{dot_style}></span>'
        f"{label}{note_html}{flag}</span>"
    )


def render_inventory_table(
    inventory: pd.DataFrame,
    total: int,
    df: pd.DataFrame,
    target_build: str,
    colors: Dict[str, str],
    pilot_labels: Optional[Dict[str, str]] = None,
) -> None:
    pilot_labels = pilot_labels or {}
    days: List[date] = sorted(df["data"].unique())
    daily = _daily_versions(df)
    days_label = " · ".join(f"{d:%d}" for d in days)

    if inventory.empty:
        body = '<div class="empty">Nenhum registro com os filtros atuais.</div>'
    else:
        rows = []
        for r in inventory.itertuples(index=False):
            build = str(r.build_atual)
            status = str(r.status_final)
            build_attrs, dot_color, note = ' class="mono"', "", ""
            if build == "—":
                build_attrs = ' class="mono inv__build--none"'
            elif build == target_build:
                build_attrs = ' class="mono inv__build--target"'
            elif is_pilot(build, target_build):
                build_attrs = f' class="mono" style="color:{_color(colors, build)}"'
                if status.startswith("PILOTO"):
                    dot_color = _color(colors, build)
                    note = pilot_labels.get(build, "")
            blocks = _activity_blocks(daily.get(str(r.id_validador), {}), days, colors)
            rows.append(
                "<tr>"
                f'<td class="inv__vehicle">{_esc(str(r.id_veiculo) or "—")}</td>'
                f'<td class="mono">{_esc(str(r.id_validador))}</td>'
                f"<td{build_attrs}>{_esc(build)}</td>"
                f'<td class="mono inv__ping">{_esc(str(r.ultimo_ping))}</td>'
                f'<td><span class="blocks">{blocks}</span></td>'
                f"<td>{_status_html(status, dot_color, note)}</td>"
                "</tr>"
            )
        body = (
            '<div class="inv__scroll"><table class="inv">'
            "<thead><tr>"
            "<th>Veículo</th><th>Validador</th><th>Build atual</th><th>Último ping</th>"
            f'<th>Atividade <span class="inv__days">{days_label}</span></th>'
            "<th>Status</th>"
            "</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div>"
        )

    legend = (
        '<span class="legend-item"><span class="legend-block legend-block--target">'
        "</span>reportou na alvo</span>"
    )
    pilot_versions = sorted(
        (v for v, role in colors.items() if role in PILOT_ROLES), key=_version_key, reverse=True
    )
    for v in pilot_versions:
        legend += (
            '<span class="legend-item"><span class="legend-block" '
            f'style="background:{_color(colors, v)}"></span>'
            f"piloto {_esc(pilot_labels.get(v) or _short(v))}</span>"
        )
    legend += (
        '<span class="legend-item"><span class="legend-block legend-block--previous">'
        "</span>reportou em versão anterior</span>"
    )
    if ROLE_OLDER in colors.values():
        legend += (
            '<span class="legend-item"><span class="legend-block legend-block--older">'
            "</span>versões mais antigas</span>"
        )
    legend += (
        '<span class="legend-item"><span class="legend-block legend-block--empty">'
        "</span>não reportou</span>"
    )
    footer = (
        '<div class="inv__foot">'
        f"<span>Mostrando {len(inventory)} de {total} "
        f"{_plural(total, 'validador', 'validadores')}</span>"
        f"{legend}"
        '<span class="inv__source mono">rj-smtr.monitoramento.gps_validador · janela de 3 dias</span>'
        "</div>"
    )
    st.markdown(body + footer, unsafe_allow_html=True)
