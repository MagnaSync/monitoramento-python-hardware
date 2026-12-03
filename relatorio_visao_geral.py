import os
import sys
from pathlib import Path
from datetime import datetime
import time

import mysql.connector
from collections import Counter
from xml.sax.saxutils import escape

import matplotlib
matplotlib.use("Agg")

import matplotlib.pyplot as plt

import ssl
import certifi

from dotenv import load_dotenv
from slack_sdk import WebClient

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet

from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    Image,
    PageBreak
)

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env", override=True)

PASTA_RELATORIOS = BASE_DIR / "gerados"

PASTA_RELATORIOS.mkdir(
    parents=True,
    exist_ok=True
)

AZUL_ESCURO = "#112136"
AZUL = "#1A4A87"
CINZA_CLARO = "#EFF5FA"
ATENCAO = "#D97706"
CRITICO = "#DC2626"

LIMITE_ATENCAO = 80
LIMITE_CRITICO = 90

def conectar_banco():

    return mysql.connector.connect(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_DATABASE")
    )

def consultar(sql, parametros=()):

    conexao = conectar_banco()
    cursor = conexao.cursor(dictionary=True)

    try:

        cursor.execute(sql, parametros)

        return cursor.fetchall()

    finally:

        cursor.close()
        conexao.close()

def executar(sql, parametros=()):

    conexao = conectar_banco()
    cursor = conexao.cursor()

    try:

        cursor.execute(sql, parametros)

        linhas_afetadas = cursor.rowcount

        conexao.commit()

        return linhas_afetadas

    except Exception:

        conexao.rollback()
        raise

    finally:

        cursor.close()
        conexao.close()

COMPONENTES = {"Processador": "CPU", "Ram": "RAM", "Disco": "Disco", "Rede - Download": "Download"}


def buscar_equipamento(id_equipamento):
    return consultar("""
        SELECT e.id, e.mac_adress, h.nome AS hospital
        FROM equipamento e JOIN hospital h ON h.id = e.hospital_id
        WHERE e.id = %s
    """, (id_equipamento,))[0]


def buscar_historico(id_equipamento, componente):
    registros = consultar("""
        SELECT data_hora, valor_captura AS valor
        FROM vw_historico_leituras
        WHERE componente = %s AND id_equipamento = %s
        ORDER BY data_hora DESC, id_leitura DESC LIMIT 12
    """, (componente, id_equipamento))
    return registros[::-1]


def buscar_alertas(id_equipamento, ultimo=False):
    sql = """
        SELECT a.id, a.data_hora, t.tipo AS componente,
               ca.classificacao, l.valor
        FROM alerta a
        JOIN categoria_alerta ca ON ca.id = a.categoria_alerta_id
        JOIN leitura l ON l.id = a.leitura_id
        JOIN equipamento e ON e.id = l.fkEquipamento
        JOIN hospital h ON h.id = e.hospital_id
        JOIN componente c ON c.id = l.fkComponente
        JOIN tipoComponente t ON t.id = c.fkTipo
        WHERE l.fkEquipamento = %s
    """
    if not ultimo:
        sql += " AND a.data_hora >= NOW() - INTERVAL 7 DAY AND a.data_hora <= NOW()"
    sql += " ORDER BY a.data_hora DESC, a.id DESC"
    if ultimo:
        sql += " LIMIT 1"
    return consultar(sql, (id_equipamento,))


def gerar_graficos(historicos, alertas, caminho_historico, caminho_alertas):
    fig, ax = plt.subplots(figsize=(9, 3))
    tem_dados = False
    for componente, cor in zip(("Processador", "Ram", "Disco"), (AZUL, ATENCAO, "#10B981")):
        registros = historicos[componente]
        if any(r["valor"] is not None for r in registros):
            tem_dados = True
            ax.plot([r["data_hora"] for r in registros],
                    [float(r["valor"]) if r["valor"] is not None else float("nan") for r in registros],
                    marker=".", label=COMPONENTES[componente], color=cor)
    ax.set_ylim(0, 105)
    ax.set_ylabel("Utilização (%)")
    ax.grid(alpha=.2)
    if tem_dados:
        ax.legend()
        fig.autofmt_xdate()
    else:
        ax.text(.5, .5, "Sem leituras", transform=ax.transAxes, ha="center")
    fig.tight_layout()
    fig.savefig(caminho_historico, dpi=180)
    plt.close(fig)

    contagem = Counter("Rede" if a["componente"].startswith("Rede") else a["componente"] for a in alertas)
    fig, ax = plt.subplots(figsize=(9, 3))
    if contagem:
        fatias, _ = ax.pie(list(contagem.values()), startangle=90,
                           colors=[AZUL, ATENCAO, "#10B981", CRITICO],
                           wedgeprops={"width": .32, "edgecolor": "white"})
        ax.legend(fatias, [f"{c}: {n}" for c, n in contagem.items()], loc="center left", bbox_to_anchor=(1, .5))
        ax.text(0, 0, str(len(alertas)), ha="center", va="center", fontsize=23)
    else:
        ax.text(.5, .5, "Nenhum alerta no período", transform=ax.transAxes, ha="center")
        ax.axis("off")
    fig.tight_layout()
    fig.savefig(caminho_alertas, dpi=180)
    plt.close(fig)


def gerar_relatorio(id_equipamento):
    equipamento = buscar_equipamento(id_equipamento)
    historicos = {c: buscar_historico(id_equipamento, c) for c in COMPONENTES}
    alertas = buscar_alertas(id_equipamento)
    ultimo = buscar_alertas(id_equipamento, ultimo=True)
    emissao = datetime.now()
    prefixo = PASTA_RELATORIOS / f"Visao_Geral_PACS_{id_equipamento}_{emissao:%Y%m%d_%H%M%S_%f}"
    pdf = prefixo.with_suffix(".pdf")
    grafico = Path(str(prefixo) + "_historico.png")
    rosca = Path(str(prefixo) + "_alertas.png")
    gerar_graficos(historicos, alertas, grafico, rosca)
    estilos = getSampleStyleSheet()
    estilos["Heading2"].textColor = colors.HexColor(AZUL)
    elementos = []

    def texto(valor, estilo="Normal"):
        elementos.append(Paragraph(escape(str(valor)), estilos[estilo]))

    def tabela(linhas, larguras):
        dados = [[Paragraph(escape(str(v)), estilos["Normal"]) if i else str(v) for v in linha] for i, linha in enumerate(linhas)]
        t = Table(dados, colWidths=larguras, repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0,0), (-1,0), colors.HexColor(AZUL_ESCURO)),
            ("TEXTCOLOR", (0,0), (-1,0), colors.white),
            ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
            ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.HexColor(CINZA_CLARO), colors.white]),
            ("VALIGN", (0,0), (-1,-1), "TOP"),
            ("TOPPADDING", (0,0), (-1,-1), 7),
            ("BOTTOMPADDING", (0,0), (-1,-1), 7),
        ]))
        elementos.append(t)

    texto(f"Hospital: {equipamento['hospital']}")
    texto(f"Equipamento PACS: {id_equipamento} | MAC: {equipamento['mac_adress']}")
    texto(f"Emissão: {emissao:%d/%m/%Y %H:%M:%S}")
    texto("Alertas: últimos 7 dias | Indicadores: última leitura disponível")
    texto("01. Indicadores de desempenho", "Heading2")
    linhas = [["Indicador", "Valor", "Data da leitura"]]
    for c, nome in COMPONENTES.items():
        r = historicos[c][-1] if historicos[c] else None
        v = float(r["valor"]) if r and r["valor"] is not None else None
        data = r["data_hora"].strftime("%d/%m/%Y %H:%M") if r else "—"
        unidade = " MB/s" if c == "Rede - Download" else "%"
        linhas.append([nome, f"{v:.2f}{unidade}" if v is not None else "Sem dados", data])
        if c == "Disco":
            linhas.append(["Espaço livre", f"{100-v:.2f}%" if v is not None else "Sem dados", data])
    linhas.append(["Alertas em 7 dias", len(alertas), "—"])
    tabela(linhas, [190, 135, 185])
    texto("02. Último incidente", "Heading2")
    if ultimo:
        a = ultimo[0]
        texto(f"{a['data_hora']:%d/%m/%Y %H:%M} | {a['componente']} | {a['classificacao']}")
    else:
        texto("Nenhum incidente registrado.")
    texto("03. Histórico de desempenho — últimas 12 leituras", "Heading2")
    elementos.append(Image(str(grafico), width=510, height=170))
    elementos.append(PageBreak())
    texto("04. Distribuição de alertas — últimos 7 dias", "Heading2")
    elementos.append(Image(str(rosca), width=510, height=170))
    texto("05. Resumo das ocorrências", "Heading2")
    texto(f"Foram registrados {len(alertas)} alertas no período.")
    texto("06. Histórico de incidentes — últimos 7 dias", "Heading2")
    if alertas:
        tabela([["Data", "Componente", "Valor", "Classificação"]] + [[a["data_hora"].strftime("%d/%m/%Y %H:%M"), a["componente"], a["valor"], a["classificacao"]] for a in alertas], [130, 155, 85, 140])
    else:
        texto("Nenhum alerta registrado no período.")
    documento = SimpleDocTemplate(str(pdf), pagesize=A4, rightMargin=36, leftMargin=36, topMargin=110, bottomMargin=45)
    try:
        documento.build(elementos, onFirstPage=personalizar_pagina, onLaterPages=personalizar_pagina)
    finally:
        grafico.unlink(missing_ok=True)
        rosca.unlink(missing_ok=True)
    return pdf


def enviar_slack(caminho_pdf, id_equipamento):

    cliente = WebClient(
        token=os.getenv("SLACK_BOT_TOKEN"),
        ssl=ssl.create_default_context(
            cafile=certifi.where()
        )
    )

    canal = os.getenv("SLACK_CHANNEL_VISAO_GERAL")

    print(f"Enviando relatório para o canal: {canal}")

    cliente.files_upload_v2(
        channel=canal,
        file=str(caminho_pdf),
        title=f"Relatório de Visão Geral - PACS {id_equipamento}",
        initial_comment=(
            "*MAGNASYNC - RELATÓRIO TÉCNICO*\n"
            f"Equipamento PACS: {id_equipamento}\n"
            "Relatório de Visão Geral\n"
            "Relatório solicitado pelo dashboard."
        )
    )

def personalizar_pagina(canvas, documento):

    largura, altura = A4

    canvas.saveState()

    # Cabeçalho
    canvas.setFillColor(colors.HexColor(AZUL_ESCURO))

    canvas.rect(
        0, altura - 85,
        largura, 85,
        fill=1, stroke=0
    )

    # Título
    canvas.setFillColor(colors.white)
    canvas.setFont("Helvetica-Bold", 17)

    canvas.drawString(
        36, altura - 33,
        "MAGNASYNC - MONITORAMENTO PACS"
    )

    # Subtítulo
    canvas.setFont("Helvetica", 11)

    canvas.drawString(
        36, altura - 58,
        "Relatório técnico de visão geral"
    )

    # Rodapé
    canvas.setFillColor(colors.HexColor("#64748B"))
    canvas.setFont("Helvetica", 8)

    canvas.drawRightString(
        largura - 36, 20,
        f"MagnaSync | Página {documento.page}"
    )

    canvas.restoreState()

def buscar_solicitacoes():

    sql = """
        SELECT
            id,
            fkEquipamento
        FROM relatorio
        WHERE status = 'PENDENTE'
            AND tipo = 'visao_geral'
        ORDER BY id ASC;
    """

    return consultar(sql)

def iniciar_solicitacao(id_relatorio):

    sql = """
        UPDATE relatorio
        SET status = 'PROCESSANDO'
        WHERE id = %s
            AND status = 'PENDENTE';
    """

    return executar(sql, (id_relatorio,)) == 1

def registrar_erro(id_relatorio, erro):

    sql = """
        UPDATE relatorio
        SET
            status = 'ERRO',
            data_conclusao = NOW(),
            mensagem_erro = %s
        WHERE id = %s
            AND status = 'PROCESSANDO';
    """

    executar(
        sql,
        (str(erro), id_relatorio)
    )

def processar_solicitacoes():

    solicitacoes = buscar_solicitacoes()

    if not solicitacoes:

        print("Nenhum relatório pendente.")

        return

    for solicitacao in solicitacoes:

        id_relatorio = solicitacao["id"]
        id_equipamento = solicitacao["fkEquipamento"]

        if not iniciar_solicitacao(id_relatorio):
            continue

        try:

            print(f"Processando relatório {id_relatorio}")
            print(f"Equipamento selecionado: {id_equipamento}")

            # Gerar o PDF
            caminho_pdf = gerar_relatorio(id_equipamento)

            # Salvar o PDF no MySQL
            salvar_relatorio_banco(
                id_relatorio,
                caminho_pdf
            )

            # Enviar ao Slack
            enviar_slack(
                caminho_pdf,
                id_equipamento
            )

            # Atualizar status no banco
            concluir_solicitacao(id_relatorio)

            print("Relatório concluído com sucesso!")

        except Exception as erro:

            print(f"Erro ao processar relatório: {erro}")

            registrar_erro(id_relatorio, erro)

def salvar_relatorio_banco(id_relatorio, caminho_pdf):

    with open(caminho_pdf, "rb") as arquivo:

        dados_pdf = arquivo.read()

    sql = """
        UPDATE relatorio
        SET
            nome_arquivo = %s,
            arquivo = %s,
            tamanho_arquivo = %s
        WHERE id = %s
            AND status = 'PROCESSANDO';
    """

    executar(
        sql,
        (
            caminho_pdf.name,
            dados_pdf,
            len(dados_pdf),
            id_relatorio
        )
    )

    print("Relatório armazenado no banco de dados.")

def concluir_solicitacao(id_relatorio):

    sql = """
        UPDATE relatorio
        SET
            status = 'CONCLUIDO',
            data_conclusao = NOW(),
            mensagem_erro = NULL
        WHERE id = %s
            AND status = 'PROCESSANDO';
    """

    executar(sql, (id_relatorio,))


if __name__ == "__main__":

    print("MAGNASYNC - Monitor de relatórios Visão Geral")

    while True:

        try:

            print(
                "\nVerificando solicitações:",
                datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            )

            processar_solicitacoes()

        except Exception as erro:

            print(f"Erro no monitoramento: {erro}")

        print("Aguardando 5 minutos...")

        time.sleep(300)