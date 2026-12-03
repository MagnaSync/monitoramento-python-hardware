"""MagnaSync: relatório de rede independente da Web Data Viz.
CLI: python relatorio-rede.py --equipamento 2 [--teste]
Serviço HTTP: python relatorio-rede.py (somente loopback).
"""
import argparse
import hmac
import io
import logging
import math
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

import mysql.connector
import numpy as np
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from dotenv import load_dotenv
from fpdf import FPDF
from flask import Flask, request, jsonify
from flask_cors import CORS
from slack_sdk import WebClient

load_dotenv(Path(__file__).with_name('.env'))
logging.basicConfig(level=logging.INFO)
LOG = logging.getLogger('relatorio-rede')
app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 4096
CORS(app, resources={r'/relatorio/rede': {'origins': os.getenv('DASHBOARD_ORIGIN', 'http://localhost:3333')}})
LOCK = threading.Lock()
AZUL = (16, 32, 54)


def conectar_banco():
    return mysql.connector.connect(host=os.environ['DB_HOST'], user=os.environ['DB_USER'],
        password=os.environ['DB_PASSWORD'], database=os.environ['DB_DATABASE'],
        port=int(os.getenv('DB_PORT', '3306')), connection_timeout=10)


def executar_consulta(cursor, sql, parametros=()):
    cursor.execute(sql, parametros)
    return cursor.fetchall()


def numero(valor):
    return float(valor) if valor is not None else None


def arredondar(valor, casas=0):
    fator = 10 ** casas
    return math.floor(valor * fator + .5) / fator if valor is not None else None


def obter_kpis(cursor, equipamento, agora):
    def ultima(componente, casas):
        linhas = executar_consulta(cursor, '''SELECT valor_captura FROM vw_historico_leituras
            WHERE componente = %s AND id_equipamento = %s
            ORDER BY id_leitura DESC LIMIT 1''', (componente, equipamento))
        return arredondar(numero(linhas[0]['valor_captura']), casas) if linhas else None
    alertas = executar_consulta(cursor, '''SELECT COUNT(a.id) AS quantidade FROM alerta a
        JOIN leitura l ON a.leitura_id = l.id JOIN componente c ON l.fkComponente = c.id
        JOIN tipoComponente tc ON c.fkTipo = tc.id
        WHERE l.fkEquipamento = %s AND tc.tipo LIKE 'Rede%%'
        AND a.data_hora BETWEEN %s AND %s''', (equipamento, agora-timedelta(hours=24), agora))[0]['quantidade']
    return {'rx': ultima('Rede - Download', 1), 'tx': ultima('Rede - Upload', 1),
            'banda': ultima('Rede - Download (%)', 0), 'alertas': alertas}


def obter_trafego(cursor, equipamento, agora):
    linhas = executar_consulta(cursor, '''SELECT componente, valor_captura, data_hora
        FROM vw_historico_leituras WHERE id_equipamento = %s
        AND componente IN ('Rede - Download', 'Rede - Upload')
        AND data_hora BETWEEN %s AND %s ORDER BY data_hora, id_leitura''',
        (equipamento, agora-timedelta(minutes=30), agora))
    minutos = {}
    for linha in linhas:
        minuto = linha['data_hora'].replace(second=0, microsecond=0)
        registro = minutos.setdefault(minuto, {'rx': None, 'tx': None})
        registro['rx' if linha['componente'] == 'Rede - Download' else 'tx'] = numero(linha['valor_captura'])
    return minutos


def obter_previsao_latencia(cursor, equipamento, agora):
    linhas = executar_consulta(cursor, '''SELECT valor_captura, data_hora FROM vw_historico_leituras
        WHERE id_equipamento = %s AND componente = 'Rede - Latência'
        AND data_hora BETWEEN %s AND %s AND valor_captura IS NOT NULL ORDER BY data_hora, id_leitura''',
        (equipamento, agora-timedelta(minutes=60), agora))
    if len(linhas) < 2:
        return [], [], [], []
    valores = np.array([float(l['valor_captura']) for l in linhas])
    datas = [l['data_hora'] for l in linhas]
    base = valores[-20:]
    b, a = np.polyfit(np.arange(len(base)), base, 1)
    intervalo = (datas[-1]-datas[0])/(len(datas)-1) or timedelta(minutes=1)
    futuro = [datas[-1]+intervalo*i for i in range(1, 11)]
    previsao = [max(0, arredondar(a+b*(len(base)-1+i))) for i in range(1, 11)]
    return datas[-15:], [arredondar(v) for v in valores[-15:]], futuro, previsao


def obter_ranking(cursor, equipamento, agora):
    return executar_consulta(cursor, '''SELECT DATE_FORMAT(data_hora, '%%Y-%%m-%%d %%H:00:00') AS inicio,
        MAX(valor_captura) AS pico FROM vw_historico_leituras
        WHERE id_equipamento = %s AND componente = 'Rede - Latência'
        AND data_hora BETWEEN %s AND %s AND valor_captura IS NOT NULL
        GROUP BY inicio ORDER BY pico DESC, inicio DESC LIMIT 5''',
        (equipamento, agora-timedelta(days=7), agora))


def coletar_dados(equipamento):
    conexao = conectar_banco()
    cursor = None
    try:
        conexao.start_transaction(consistent_snapshot=True, isolation_level='REPEATABLE READ', readonly=True)
        cursor = conexao.cursor(dictionary=True)
        info = executar_consulta(cursor, '''SELECT e.id, e.mac_adress, h.nome AS hospital
            FROM equipamento e JOIN hospital h ON h.id=e.hospital_id WHERE e.id=%s''', (equipamento,))
        if not info:
            raise LookupError('Equipamento não encontrado')
        agora = executar_consulta(cursor, 'SELECT NOW() AS agora')[0]['agora']
        return dict(info=info[0], agora=agora, kpis=obter_kpis(cursor,equipamento,agora),
            trafego=obter_trafego(cursor,equipamento,agora), latencia=obter_previsao_latencia(cursor,equipamento,agora),
            ranking=obter_ranking(cursor,equipamento,agora))
    finally:
        if cursor is not None:
            cursor.close()
        conexao.close()


def classificar_banda(v):
    return 'Sem dados' if v is None else 'Crítico' if v >= 80 else 'Atenção' if v >= 70 else 'Normal'


def classificar_latencia(v):
    return 'Crítico' if v > 90 else 'Atenção' if v > 30 else 'Estável'


def figura(titulo, unidade):
    fig = Figure(figsize=(10, 4), layout='tight')
    FigureCanvasAgg(fig)
    ax = fig.subplots()
    ax.set(title=titulo, ylabel=unidade, xlabel='Horário')
    ax.set_ylim(bottom=0)
    ax.grid(alpha=.2)
    return fig, ax


def imagem(fig):
    buffer = io.BytesIO()
    fig.savefig(buffer, format='png', dpi=180)
    buffer.seek(0)
    return buffer


def eixos(ax, datas):
    passo = max(1, math.ceil(len(datas)/10))
    indices = list(range(0,len(datas),passo))
    ax.set_xticks(indices, [datas[i].strftime('%H:%M') for i in indices], rotation=35)


def gerar_grafico_trafego(dados):
    fig, ax = figura('Histórico de tráfego - últimos 30 minutos', 'Mbps')
    datas = list(dados)
    for chave, nome, cor in [('rx','Recepção (Rx)','#1A4A87'),('tx','Envio (Tx)','#16A34A')]:
        ax.plot(range(len(datas)), [dados[d][chave] if dados[d][chave] is not None else np.nan for d in datas], label=nome, color=cor, marker='.', linewidth=2)
    eixos(ax,datas)
    if not datas:
        ax.text(.5,.5,'Sem capturas recentes',transform=ax.transAxes,ha='center')
    ax.legend()
    return imagem(fig)


def gerar_grafico_latencia(dados):
    fig, ax = figura('Histórico e previsão de latência', 'ms')
    datas, valores, futuro, previsao = dados
    if datas:
        ax.plot(range(len(datas)), valores, label='Medida', color='#1A4A87', marker='.')
        ax.plot(range(len(datas)-1,len(datas)+len(futuro)), [valores[-1]]+previsao, '--', label='Previsão', color='#64748B')
    else:
        ax.text(.5,.5,'Dados insuficientes para previsão',transform=ax.transAxes,ha='center')
    ax.axhline(30, color='#D97706', linestyle='--', label='Atenção: 30 ms')
    ax.axhline(90, color='#DC2626', linestyle='--', label='Crítico: 90 ms')
    eixos(ax,datas+futuro)
    ax.legend(loc='best')
    return imagem(fig)


def texto(v):
    return str(v).encode('latin-1',errors='replace').decode('latin-1')


def fmt(v, unidade='', casas=1):
    return 'Sem dados' if v is None else f'{v:.{casas}f}'.replace('.',',')+unidade


class Relatorio(FPDF):
    def header(self):
        self.set_fill_color(*AZUL)
        self.rect(0,0,210,30,'F')
        self.set_text_color(255,255,255)
        self.set_font('Helvetica','B',16)
        self.set_xy(12,6)
        self.cell(0,8,'MAGNASYNC - MONITORAMENTO PACS')
        self.set_xy(12,16)
        self.set_font('Helvetica','',11)
        self.cell(0,7,'Relatório de monitoramento de rede')
        self.set_text_color(16,32,54)
        self.set_y(37)

    def footer(self):
        self.set_y(-15)
        self.set_font('Helvetica','',9)
        self.set_text_color(100,116,139)
        self.cell(0,8,f'MagnaSync | Página {self.page_no()}/{{nb}}',align='R')

    def secao(self,titulo):
        self.set_font('Helvetica','B',13)
        self.set_text_color(26,74,135)
        self.multi_cell(0,8,texto(titulo),new_x='LMARGIN',new_y='NEXT')
        self.set_text_color(*AZUL)

    def linha(self,valor):
        self.set_font('Helvetica','',11)
        self.multi_cell(0,6,texto(valor),new_x='LMARGIN',new_y='NEXT')

    def tabela(self,linhas,larguras):
        for i,linha in enumerate(linhas):
            self.set_font('Helvetica','B' if i==0 else '',10)
            self.set_fill_color(*(AZUL if i==0 else (242,247,252) if i%2 else (255,255,255)))
            self.set_text_color(*( (255,255,255) if i==0 else AZUL))
            for valor,w in zip(linha,larguras):
                self.cell(w,9,texto(valor),border=0,fill=True)
            self.ln(9)
        self.set_text_color(*AZUL)
        self.ln(4)


def gerar_pdf(dados):
    pdf = Relatorio()
    pdf.set_margins(12,37,12)
    pdf.set_auto_page_break(True,20)
    pdf.alias_nb_pages()
    pdf.set_title('MagnaSync - Relatório de Rede')
    info,k = dados['info'],dados['kpis']
    pdf.add_page()
    pdf.linha(f"Hospital: {info['hospital']}")
    pdf.linha(f"Equipamento PACS: {info['id']} | MAC: {info['mac_adress']}")
    pdf.linha(f"Emissão (horário do banco): {dados['agora']:%d/%m/%Y %H:%M:%S}")
    pdf.ln(5)
    pdf.secao('01. Indicadores de desempenho')
    pdf.tabela([['Indicador','Valor','Status'],['Recepção (Rx)',fmt(k['rx'],' Mbps'),'--'],
        ['Envio (Tx)',fmt(k['tx'],' Mbps'),'--'],['Utilização da banda',fmt(k['banda'],'%',0),classificar_banda(k['banda'])],
        ['Alertas de rede - 24h',str(k['alertas']),'Relatados' if k['alertas'] else 'Nenhum']], [88,48,50])
    pdf.secao('02. Histórico de tráfego Rx e Tx')
    pdf.image(gerar_grafico_trafego(dados['trafego']),w=186)
    pdf.linha('Últimos 30 minutos. Ausência de captura não equivale a zero.')
    pdf.add_page()
    pdf.secao('03. Histórico e previsão de latência')
    pdf.image(gerar_grafico_latencia(dados['latencia']),w=186)
    pdf.linha('Últimos 15 pontos medidos e 10 previstos; regressão linear com até 20 capturas dos últimos 60 minutos.')
    pdf.ln(6)
    pdf.secao('04. Parâmetros de monitoramento')
    pdf.tabela([['Classificação','Latência','Banda'],['Normal / Estável','Até 30 ms','Abaixo de 70%'],['Atenção','Acima de 30 até 90 ms','70% a menos de 80%'],['Crítico','Acima de 90 ms','80% ou mais']], [49,70,67])
    pdf.linha('A previsão é uma estimativa estatística, não uma garantia de desempenho futuro.')
    pdf.add_page()
    pdf.secao('05. Ranking de maiores picos de latência')
    pdf.linha('Cinco maiores picos por intervalo de uma hora nos últimos sete dias.')
    linhas = [['Pos.','Data','Intervalo','Latência','Status']]
    for i,r in enumerate(dados['ranking'],1):
        inicio = datetime.fromisoformat(r['inicio'])
        fim = inicio+timedelta(hours=1)
        linhas.append([i,inicio.strftime('%d/%m/%Y'),f'{inicio:%H:%M} - {fim:%H:%M}',fmt(float(r['pico']),' ms'),classificar_latencia(float(r['pico']))])
    if not dados['ranking']:
        linhas.append(['--','--','--','--','Sem dados'])
    pdf.tabela(linhas,[15,36,48,40,47])
    pdf.linha('Fonte: banco MySQL MagnaSync. Alertas representam ocorrências registradas, não necessariamente incidentes ainda ativos.')
    return bytes(pdf.output())


def enviar_relatorio_slack(pdf,equipamento):
    token = os.environ['SLACK_BOT_TOKEN']
    canal = os.environ['SLACK_CHANNEL_ID']
    if not token or not canal:
        raise RuntimeError('Credenciais Slack ausentes')
    cliente = WebClient(token=token,timeout=30)
    resultado = cliente.files_upload_v2(channel=canal,file=pdf,
        filename=f'MagnaSync_Rede_PACS_{equipamento}_{datetime.now():%Y%m%d_%H%M%S}.pdf',
        title=f'Relatório de Rede - PACS {equipamento}',initial_comment=f'Relatório de monitoramento de rede - PACS {equipamento}')
    if not resultado.get('ok'):
        raise RuntimeError('Upload não confirmado')
    arquivo = resultado.get('file') or (resultado.get('files') or [{}])[0]
    url = arquivo.get('permalink') or os.environ.get('SLACK_CHANNEL_URL')
    if not url:
        raise RuntimeError('Arquivo enviado, mas link indisponível')
    return url


def gerar_relatorio(equipamento):
    with LOCK:
        return gerar_pdf(coletar_dados(equipamento))


@app.post('/relatorio/rede')
def relatorio_rede():
    # Chave somente para testes servidor-servidor. Não coloque no JavaScript público.
    # Antes de liberar a dashboard, substituir por autenticação e autorização por hospital.
    chave = os.getenv('RELATORIO_TEST_TOKEN','')
    if not chave or not hmac.compare_digest(request.headers.get('Authorization',''),f'Bearer {chave}'):
        return jsonify(mensagem='Acesso não autorizado'),401
    dados = request.get_json(silent=True)
    equipamento = dados.get('id_equipamento') if isinstance(dados,dict) else None
    if type(equipamento) is not int or equipamento <= 0:
        return jsonify(mensagem='ID inválido'),400
    try:
        pdf = gerar_relatorio(equipamento)
        url = enviar_relatorio_slack(pdf,equipamento)
        return jsonify(sucesso=True,slackUrl=url)
    except LookupError:
        return jsonify(mensagem='Equipamento não encontrado'),404
    except Exception as erro:
        LOG.error('Falha no relatório: %s',type(erro).__name__)
        return jsonify(mensagem='Falha ao gerar ou publicar relatório'),500


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--equipamento',type=int)
    parser.add_argument('--teste',action='store_true',help='Gera PDF em memória sem enviar ao Slack')
    args = parser.parse_args()
    if args.equipamento is not None:
        if args.equipamento <= 0:
            parser.error('ID deve ser positivo')
        pdf = gerar_relatorio(args.equipamento)
        print(f'PDF gerado em memória: {len(pdf)} bytes')
        if not args.teste:
            print(enviar_relatorio_slack(pdf,args.equipamento))
    else:
        app.run(host='127.0.0.1',port=5000,debug=False)

print("teste")