import os
import sys
from datetime import datetime
import requests
from dotenv import load_dotenv
from mysql.connector import connection
from fpdf import FPDF
from fpdf.fonts import FontFace

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(BASE_DIR, ".env.dev"))
load_dotenv(os.path.join(BASE_DIR, ".env"))

FONTE_REGULAR = os.path.join(BASE_DIR, "public", "assets", "fonts", "Garet-Book.woff")
FONTE_NEGRITO = os.path.join(BASE_DIR, "public", "assets", "fonts", "Garet-Heavy.woff")
AZUL_ESCURO = (11, 25, 44)
AZUL_TITULO = (26, 74, 135)
FUNDO_ZEBRA = (242, 247, 252)
TEXTO_ESCURO = (15, 23, 42)
TEXTO_CINZA = (100, 116, 139)
ESTILO_CABECALHO = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=AZUL_ESCURO)


# Classe base do PDF com cabeçalho e rodapé padrão MagnaSync
class RelatorioAdminPDF(FPDF):
    def __init__(self):
        super().__init__()
        if os.path.exists(FONTE_REGULAR) and os.path.exists(FONTE_NEGRITO):
            self.add_font("Garet", "", FONTE_REGULAR)
            self.add_font("Garet", "B", FONTE_NEGRITO)
            self.fonte = "Garet"
        else:
            self.fonte = "Helvetica"

    def header(self):
        self.set_fill_color(*AZUL_ESCURO)
        self.rect(0, 0, 210, 26, style="F")

        self.set_xy(12, 6)
        self.set_font(self.fonte, "B", 13.5)
        self.set_text_color(255, 255, 255)
        self.cell(0, 7, "MAGNASYNC - GOVERNANÇA & SLA", new_x="LMARGIN", new_y="NEXT")

        self.set_x(12)
        self.set_font(self.fonte, "", 9)
        self.set_text_color(203, 213, 225)
        self.cell(0, 5, "Relatório executivo dos hospitais monitorados", new_x="LMARGIN", new_y="NEXT")
        self.set_y(32)

    def footer(self):
        self.set_y(-14)
        self.set_font(self.fonte, "", 8.5)
        self.set_text_color(*TEXTO_CINZA)
        self.cell(0, 8, f"MagnaSync | Página {self.page_no()}/{{nb}}", align="R")


# Escreve o título numerado de cada seção do relatório
def titulo_secao(pdf, texto):
    pdf.set_font(pdf.fonte, "B", 11)
    pdf.set_text_color(*AZUL_TITULO)
    pdf.cell(0, 8, texto, new_x="LMARGIN", new_y="NEXT")


# Consulta as views vw_hospitais_base e vw_incidentes no MySQL
def buscar_dados():
    conexao = connection.MySQLConnection(
        host=os.environ.get("DB_HOST", "localhost"),
        user=os.environ.get("DB_USER", "root"),
        password=os.environ.get("DB_PASSWORD", ""),
        database=os.environ.get("DB_DATABASE", "magnasync"),
        port=int(os.environ.get("DB_PORT", 3306))
    )
    cursor = conexao.cursor(dictionary=True)

    cursor.execute("SELECT * FROM vw_hospitais_base")
    hospitais = cursor.fetchall()

    cursor.execute("SELECT * FROM vw_incidentes ORDER BY data_hora DESC")
    incidentes = cursor.fetchall()

    cursor.close()
    conexao.close()
    return hospitais, incidentes


# Envia o PDF gerado para o canal de relatórios no Slack
def enviar_pdf_slack(caminho):
    token = os.environ.get("SLACK_BOT")
    canal = os.environ.get("SLACK_CHANNEL")
    if not token or not canal:
        raise RuntimeError("SLACK_BOT ou SLACK_CHANNEL não configurado.")

    headers = {"Authorization": f"Bearer {token}"}
    tamanho = os.path.getsize(caminho)
    nome = os.path.basename(caminho)

    r1 = requests.get(
        "https://slack.com/api/files.getUploadURLExternal",
        headers=headers,
        params={"filename": nome, "length": tamanho},
        timeout=10,
    ).json()
    if not r1.get("ok"):
        raise RuntimeError(f"Erro Slack upload URL: {r1}")

    with open(caminho, "rb") as arq:
        requests.post(r1["upload_url"], files={"file": arq}, timeout=15).raise_for_status()

    r3 = requests.post(
        "https://slack.com/api/files.completeUploadExternal",
        headers=headers,
        json={
            "files": [{"id": r1["file_id"], "title": "Relatório Executivo MagnaSync"}],
            "channel_id": canal,
            "initial_comment": "Novo relatório executivo dos Hospitais Monitorados gerado.",
        },
        timeout=10,
    ).json()
    if not r3.get("ok"):
        raise RuntimeError(f"Erro Slack completeUpload: {r3}")


# Processa os dados das views e gera o arquivo relatorio-admin.pdf
def gerar_relatorio():
    hospitais, incidentes = buscar_dados()

    total_servidores = 0
    chamados_vistos = {}
    tempos_resolucao = []

    for i in incidentes:
        if i["chamado_id"] is not None:
            chamados_vistos[i["chamado_id"]] = i["status_chamado"]
        if i["status_chamado"] == "Finalizado" and i["tempo_resolucao_min"] is not None:
            tempos_resolucao.append(float(i["tempo_resolucao_min"]))

    abertos_globais = sum(1 for s in chamados_vistos.values() if s in ("Aberto", "Em Andamento"))
    finalizados_globais = sum(1 for s in chamados_vistos.values() if s == "Finalizado")
    total_chamados = len(chamados_vistos)
    taxa_resolucao = round((finalizados_globais * 100) / total_chamados) if total_chamados else 0
    mttr_global = round(sum(tempos_resolucao) / len(tempos_resolucao)) if tempos_resolucao else 0

    for h in hospitais:
        total_servidores += int(h["total_maquinas"] or 0)
        graves = set()
        abertos = set()
        componentes = {}
        qtd = 0

        for i in incidentes:
            if i["hospital_id"] != h["hospital_id"]:
                continue
            qtd += 1
            if i["severidade"] in ("Crítico", "Bloqueio"):
                graves.add(i["alerta_id"])
            if i["chamado_id"] is not None and i["status_chamado"] in ("Aberto", "Em Andamento"):
                abertos.add(i["chamado_id"])
            comp = i["componente"]
            componentes[comp] = componentes.get(comp, 0) + 1

        h["criticos"] = "--" if qtd == 0 else str(len(graves))
        h["abertos"] = "--" if qtd == 0 else str(len(abertos))
        h["gargalo"] = "--" if qtd == 0 else max(componentes, key=componentes.get)

    pdf = RelatorioAdminPDF()
    pdf.set_margins(12, 32, 12)
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.alias_nb_pages()
    pdf.add_page()

    pdf.set_font(pdf.fonte, "", 9.5)
    pdf.set_text_color(*TEXTO_ESCURO)
    pdf.cell(0, 5.5, "Persona: Admin Geral MagnaSync", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 5.5, "Escopo: Todos os Hospitais - Visão Global", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 5.5, f"Emissão: {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(5)

    titulo_secao(pdf, "01. Indicadores de desempenho")
    pdf.set_font(pdf.fonte, "", 8.5)
    pdf.set_text_color(*TEXTO_ESCURO)

    status_mttr = "Dentro da meta" if (mttr_global == 0 or mttr_global <= 60) else "Acima da meta"
    indicadores = [
        ("Clientes Ativos", str(len(hospitais)), "Hospitais monitorados"),
        ("Servidores PACS", str(total_servidores), "Equipamentos ativos"),
        ("Taxa de Resolução", f"{taxa_resolucao}%", f"{finalizados_globais} de {total_chamados} resolvidos"),
        ("Chamados em Aberto", str(abertos_globais), "Abertos ou em andamento"),
        ("MTTR Médio", f"{mttr_global} min" if mttr_global > 0 else "--", status_mttr),
    ]

    with pdf.table(
        col_widths=(72, 46, 68),
        borders_layout="HORIZONTAL_LINES",
        cell_fill_color=FUNDO_ZEBRA,
        cell_fill_mode="ROWS",
        headings_style=ESTILO_CABECALHO,
        line_height=7,
    ) as tabela:
        cab = tabela.row()
        cab.cell("Indicador")
        cab.cell("Valor")
        cab.cell("Status")
        for ind, val, st in indicadores:
            linha = tabela.row()
            linha.cell(ind)
            linha.cell(val)
            linha.cell(st)

    pdf.ln(6)

    titulo_secao(pdf, "02. Resumo de saúde por hospital")
    pdf.set_font(pdf.fonte, "", 8)
    pdf.set_text_color(*TEXTO_ESCURO)

    with pdf.table(
        col_widths=(50, 26, 18, 24, 24, 44),
        borders_layout="HORIZONTAL_LINES",
        cell_fill_color=FUNDO_ZEBRA,
        cell_fill_mode="ROWS",
        headings_style=ESTILO_CABECALHO,
        line_height=7,
    ) as tabela:
        cab = tabela.row()
        for col in ("Hospital", "Desde", "PACS", "Críticos", "Abertos", "Principal Gargalo"):
            cab.cell(col)
        for h in hospitais:
            linha = tabela.row()
            linha.cell(str(h["nome_cliente"]))
            linha.cell(str(h["cliente_desde"] or "--"))
            linha.cell(str(int(h["total_maquinas"] or 0)))
            linha.cell(h["criticos"])
            linha.cell(h["abertos"])
            linha.cell(h["gargalo"])

    pdf.ln(4)
    pdf.set_font(pdf.fonte, "", 8.5)
    pdf.set_text_color(*TEXTO_CINZA)
    pdf.cell(0, 5, "Fonte: banco de dados MySQL MagnaSync (views vw_hospitais_base e vw_incidentes).", new_x="LMARGIN", new_y="NEXT")

    caminho_pdf = os.path.join(BASE_DIR, "monitoramento-python-hardware", "relatorio-admin.pdf")
    pdf.output(caminho_pdf)
    print("PDF gerado com sucesso!")
    return caminho_pdf


if __name__ == "__main__":
    caminho_gerado = gerar_relatorio()
    if len(sys.argv) > 1 and sys.argv[1] == "slack":
        enviar_pdf_slack(caminho_gerado)
        print("PDF enviado para o Slack!")
