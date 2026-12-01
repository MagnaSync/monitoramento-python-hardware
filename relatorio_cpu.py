import os
import sys
from pathlib import Path
from datetime import datetime
import time

import mysql.connector
import numpy as np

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

load_dotenv(BASE_DIR.parent / ".env")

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

def buscar_historico(id_equipamento):

    sql = """
        SELECT
            data_hora,
            valor
        FROM leitura
        WHERE fkEquipamento = %s
            AND fkComponente = 8
            AND fkMetrica = 3
            AND data_hora >= CURDATE() - INTERVAL 6 DAY
            AND data_hora <= NOW()
        ORDER BY data_hora ASC;
    """

    resultado = consultar(sql, (id_equipamento,))

    print(f"Equipamento: {id_equipamento}")
    print(f"Leituras encontradas: {len(resultado)}")

    return resultado

def calcular_indicadores(historico):

    valores = [
        float(registro["valor"])
        for registro in historico
        if registro["valor"] is not None
    ]

    if not valores:

        return {
            "media": None,
            "pico": None,
            "p95": None
        }

    return {
        "media": round(float(np.mean(valores)), 2),
        "pico": round(float(np.max(valores)), 2),
        "p95": round(float(np.percentile(valores, 95)), 2)
    }

def buscar_alertas(id_equipamento):

    sql = """
        SELECT
            a.id AS id_alerta,
            a.data_hora,
            l.valor AS uso_cpu,
            ca.classificacao
        FROM alerta a
        JOIN leitura l
            ON l.id = a.leitura_id
        JOIN componente c
            ON c.id = l.fkComponente
        JOIN tipoComponente t
            ON t.id = c.fkTipo
        JOIN categoria_alerta ca
            ON ca.id = a.categoria_alerta_id
        JOIN unidade u
            ON u.id = c.fkUnidade
        WHERE t.tipo = 'Processador'
            AND u.medida = '%'
            AND l.fkEquipamento = %s
            AND a.data_hora >= CURDATE() - INTERVAL 6 DAY
            AND a.data_hora <= NOW()
        ORDER BY a.data_hora ASC;
    """

    return consultar(sql, (id_equipamento,))

def calcular_tempo_alerta(alertas):

    minutos = {
        alerta["data_hora"].replace(
            second=0,
            microsecond=0
        )
        for alerta in alertas
    }

    return len(minutos)

def identificar_status(valor):

    if valor is None:
        return "Sem dados"

    if valor >= LIMITE_CRITICO:
        return "Crítico"

    if valor >= LIMITE_ATENCAO:
        return "Atenção"

    return "Normal"

def gerar_grafico_historico(historico, caminho):

    registros = [
        registro for registro in historico
        if registro["valor"] is not None
    ]

    datas = [
        registro["data_hora"]
        for registro in registros
    ]

    valores = [
        float(registro["valor"])
        for registro in registros
    ]

    fig, ax = plt.subplots(figsize=(10, 3.5))

    if valores:

        ax.plot(
            datas,
            valores,
            color=AZUL,
            linewidth=1.5,
            marker=".",
            markersize=2,
            label="Utilização da CPU"
        )

    else:

        ax.text(
            0.5,
            0.5,
            "Nenhuma leitura encontrada no período",
            transform=ax.transAxes,
            ha="center",
            va="center",
            fontsize=12,
            color="#64748B"
        )

        ax.set_xticks([])

    ax.axhline(
        LIMITE_ATENCAO,
        color=ATENCAO,
        linestyle="--",
        label="Atenção - 80%"
    )

    ax.axhline(
        LIMITE_CRITICO,
        color=CRITICO,
        linestyle="--",
        label="Crítico - 90%"
    )

    ax.set_title("Histórico de utilização da CPU")

    ax.set_ylabel("Utilização (%)")

    ax.set_ylim(0, 105)

    ax.grid(alpha=0.2)

    ax.legend(loc="upper left")

    fig.autofmt_xdate()

    fig.tight_layout()

    fig.savefig(caminho, dpi=180)

    plt.close(fig)

def enviar_slack(caminho_pdf, id_equipamento):

    cliente = WebClient(
        token=os.getenv("SLACK_BOT_TOKEN"),
        ssl=ssl.create_default_context(
            cafile=certifi.where()
        )
)

    cliente.files_upload_v2(
        channel=os.getenv("SLACK_CHANNEL_ID"),
        file=str(caminho_pdf),
        title=f"Relatório de CPU - PACS {id_equipamento}",
        initial_comment=(
            "*MAGNASYNC - RELATÓRIO TÉCNICO*\n"
            f"Equipamento PACS: {id_equipamento}\n"
            "Componente: Processador\n"
            "Período: Últimos 7 dias\n"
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
        "Relatório técnico de monitoramento de CPU"
    )

    # Rodapé
    canvas.setFillColor(colors.HexColor("#64748B"))
    canvas.setFont("Helvetica", 8)

    canvas.drawRightString(
        largura - 36, 20,
        f"MagnaSync | Página {documento.page}"
    )

    canvas.restoreState()

def gerar_relatorio(id_equipamento):

    print(f"Gerando relatório do PACS {id_equipamento}")

    # Buscar dados no banco
    historico = buscar_historico(id_equipamento)
    alertas = buscar_alertas(id_equipamento)

    # Calcular indicadores
    indicadores = calcular_indicadores(historico)
    tempo_alerta = calcular_tempo_alerta(alertas)

    # Definir nomes dos arquivos
    emissao = datetime.now()
    identificador = emissao.strftime("%Y%m%d_%H%M%S_%f")

    caminho_pdf = PASTA_RELATORIOS / (
        f"Relatorio_CPU_PACS_{id_equipamento}_{identificador}.pdf"
    )

    caminho_grafico = PASTA_RELATORIOS / (
        f"historico_{id_equipamento}_{identificador}.png"
    )

    # Gerar gráfico
    historico = [
        registro for registro in historico
        if registro["valor"] is not None
    ]

    gerar_grafico_historico(historico, caminho_grafico)

    # Configurar documento
    documento = SimpleDocTemplate(
        str(caminho_pdf),
        pagesize=A4,
        rightMargin=36,
        leftMargin=36,
        topMargin=110,
        bottomMargin=45
    )

    estilos = getSampleStyleSheet()

    estilos["Heading2"].textColor = colors.HexColor(AZUL)

    elementos = []

    # Identificação do equipamento
    elementos.append(
        Paragraph(
            f"Equipamento PACS: {id_equipamento}",
            estilos["Normal"]
        )
    )

    elementos.append(
        Paragraph(
            "Período: Últimos 7 dias",
            estilos["Normal"]
        )
    )

    elementos.append(
        Paragraph(
            f"Emissão: {emissao.strftime('%d/%m/%Y %H:%M:%S')}",
            estilos["Normal"]
        )
    )

    elementos.append(Spacer(1, 20))

    # Indicadores de desempenho
    elementos.append(
        Paragraph(
            "01. Indicadores de desempenho",
            estilos["Heading2"]
        )
    )

    def formatar_percentual(valor):

        if valor is None:
            return "Sem dados"

        return f"{valor:.2f}%"

    dados_tabela = [
        ["Indicador", "Valor", "Status"],

        [
            "Uso médio da CPU",
            formatar_percentual(indicadores["media"]),
            identificar_status(indicadores["media"])
        ],

        [
            "Percentil 95 (P95)",
            formatar_percentual(indicadores["p95"]),
            identificar_status(indicadores["p95"])
        ],

        [
            "Pico de utilização",
            formatar_percentual(indicadores["pico"]),
            identificar_status(indicadores["pico"])
        ],

        [
            "Total de alertas",
            str(len(alertas)),
            "Registrados"
        ],

        [
            "Tempo acumulado em alerta",
            f"{tempo_alerta // 60}h {tempo_alerta % 60}min",
            "Estimado"
        ]
    ]

    tabela = Table(
        dados_tabela,
        colWidths=[245, 135, 143]
    )

    tabela.setStyle(TableStyle([

        ("BACKGROUND", (0, 0), (-1, 0),
         colors.HexColor(AZUL_ESCURO)),

        ("TEXTCOLOR", (0, 0), (-1, 0),
         colors.white),

        ("FONTNAME", (0, 0), (-1, 0),
         "Helvetica-Bold"),

        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
         [colors.HexColor(CINZA_CLARO), colors.white]),

        ("FONTSIZE", (0, 0), (-1, -1), 10),

        ("TOPPADDING", (0, 0), (-1, -1), 10),

        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),

        ("VALIGN", (0, 0), (-1, -1), "MIDDLE")

    ]))

    elementos.append(tabela)

    elementos.append(Spacer(1, 20))

    # Histórico de utilização
    elementos.append(
        Paragraph(
            "02. Histórico de utilização da CPU",
            estilos["Heading2"]
        )
    )

    elementos.append(
        Image(
            str(caminho_grafico),
            width=510,
            height=178.5
        )
    )

    elementos.append(Spacer(1, 20))

    # Resumo das ocorrências
    elementos.append(
        Paragraph(
            "03. Resumo das ocorrências",
            estilos["Heading2"]
        )
    )

    elementos.append(
        Paragraph(
            f"Foram registrados {len(alertas)} alertas "
            f"durante o período analisado, totalizando "
            f"{tempo_alerta} minutos estimados em alerta.",
            estilos["Normal"]
        )
    )

    # Construir PDF
    documento.build(
        elementos,
        onFirstPage=personalizar_pagina,
        onLaterPages=personalizar_pagina
    )

    print(f"PDF gerado: {caminho_pdf}")

    return caminho_pdf

def buscar_solicitacoes():

    sql = """
        SELECT
            id,
            fkEquipamento
        FROM relatorio
        WHERE status = 'PENDENTE'
            AND tipo = 'processador'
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

    print("MAGNASYNC - Monitor de relatórios CPU")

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