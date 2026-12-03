import time as t
import os
import requests
from datetime import datetime

import psutil as p
from mysql.connector import connection
from dotenv import load_dotenv

load_dotenv()   # carrega as variáveis do arquivo .env

INTERVALO_CAPTURA = 5
    # segundos entre leituras
CICLOS_PROCESSOS = 1       # grava os processos da RAM a cada N ciclos (1 = a cada leitura)
GRAVAR_PROCESSOS = True    # False desliga a gravação dos processos (card "maior consumo" da dashboard de RAM)
GB = 1024 ** 3
MB = 1000000
MIB = 1024 ** 2

SLACK_WEBHOOK_URL = os.environ.get("SLACK_WEBHOOK_URL")

ARGUMENTOS = {"disk_usage": "/", "cpu_percent": 1}

CATEGORIAS = {"Atenção": 1, "Crítico": 2, "Bloqueio": 3}   # ids da tabela categoria_alerta

conexao = connection.MySQLConnection(
    host=os.environ["DB_HOST"],
    user=os.environ["DB_USER"],
    password=os.environ["DB_PASSWORD"],
    database=os.environ["DB_DATABASE"],
)
conexao.autocommit = True   # assim o menu enxerga o que for inserido no banco sem reiniciar
cursor = conexao.cursor()


def pegar_mac():
    stats = p.net_if_stats()
    for interface, enderecos in p.net_if_addrs().items():
        if interface not in stats or not stats[interface].isup:
            continue
        for endereco in enderecos:
            if endereco.family == p.AF_LINK:
                so_digitos = endereco.address.replace("-", "").replace(":", "")
                if so_digitos != "" and so_digitos != "000000000000":
                    return endereco.address.replace("-", ":").upper()
    return None


def buscar_equipamento(mac):
    cursor.execute("SELECT id FROM equipamento WHERE mac_adress = %s", (mac,))
    resultado = cursor.fetchone()
    if resultado is None:
        return None
    return resultado[0]


# CADASTRO DA MÁQUINA

def cadastrar_maquina(mac):
    if buscar_equipamento(mac) is not None:
        print("\nEsta máquina já está cadastrada. Faça o login.")
        return

    cursor.execute("SELECT id, nome FROM hospital")
    hospitais = cursor.fetchall()

    if len(hospitais) == 0:
        print("\nNenhum hospital cadastrado no banco.")
        return

    print("\nHospitais cadastrados:")
    for hospital in hospitais:
        print(f"{hospital[0]} - {hospital[1]}")

    hospital_id = input("ID do hospital: ").strip()
    if hospital_id not in [str(hospital[0]) for hospital in hospitais]:
        print("\nHospital inválido.")
        return

    cursor.execute("INSERT INTO equipamento (mac_adress, hospital_id) VALUES (%s, %s)", (mac, hospital_id))

    print("\nMáquina cadastrada! Faça o login acessando a Opção 1.")


# Componentes que não mudam da máquina (cadastra na tabela componente se ainda não existir)

def detectar_componentes():
    nucleos_logicos = p.cpu_count(logical=True)
    nucleos_fisicos = p.cpu_count(logical=False) or nucleos_logicos
    return [
        ("Ram", round(p.virtual_memory().total / GB), "GB"),
        ("Disco", round(p.disk_usage("/").total / GB), "GB"),
        ("Processador", nucleos_fisicos, "NucleosFisicos"),
        ("Processador", nucleos_logicos, "NucleosLogicos"),
    ]


def pegar_componente(tipo, valor, medida):
    cursor.execute(
        "SELECT c.id FROM componente c "
        "JOIN tipoComponente t ON t.id = c.fkTipo "
        "JOIN unidade u ON u.id = c.fkUnidade "
        "WHERE t.tipo = %s AND c.valor = %s AND u.medida = %s", (tipo, valor, medida))
    resultado = cursor.fetchone()
    if resultado is not None:
        return resultado[0]

    cursor.execute("SELECT id FROM tipoComponente WHERE tipo = %s", (tipo,))
    id_tipo = cursor.fetchone()
    cursor.execute("SELECT id FROM unidade WHERE medida = %s", (medida,))
    id_unidade = cursor.fetchone()

    if id_tipo is None or id_unidade is None:
        print(f"Não foi possível cadastrar {tipo} {valor} {medida}: tipo ou unidade não existe no banco.")
        return None

    cursor.execute(
        "INSERT INTO componente (valor, fkTipo, fkUnidade) VALUES (%s, %s, %s)",
        (valor, id_tipo[0], id_unidade[0]))
    print(f"Componente cadastrado: {tipo} - {valor} {medida}")
    return cursor.lastrowid


def verificar_componentes():
    print("\nVerificando os componentes da máquina...")
    ids = []
    for tipo, valor, medida in detectar_componentes():
        id_componente = pegar_componente(tipo, valor, medida)
        if id_componente is not None:
            ids.append(id_componente)
    return ids


def listar_componentes(ids):
    marcadores = ", ".join(["%s"] * len(ids))
    cursor.execute(
        "SELECT c.id, t.id, t.tipo, c.valor, u.medida "
        "FROM componente c "
        "JOIN tipoComponente t ON t.id = c.fkTipo "
        "JOIN unidade u ON u.id = c.fkUnidade "
        f"WHERE c.id IN ({marcadores}) ORDER BY c.id", ids)
    return cursor.fetchall()


def mostrar_componentes(componentes):
    for i in range(len(componentes)):
        c = componentes[i]
        print(f"{i + 1} - {c[2]} - {c[3]} {c[4]}")
    print("0 - Voltar")


def escolher(lista):
    escolha = input("Digite o que você quer: ").strip()
    if escolha.isdigit() and 1 <= int(escolha) <= len(lista):
        return lista[int(escolha) - 1]
    if escolha != "0":
        print("\nOpção inválida.")
    return None


# Leitura do valor o comando vem do banco

def ler_valor(biblioteca, comando, medida):
    if biblioteca != "psutil":
        raise Exception(f"biblioteca {biblioteca} não suportada")

    # ex.: 'virtual_memory.percent' -> psutil.virtual_memory().percent
    partes = comando.split(".")
    funcao = getattr(p, partes[0])

    if partes[0] in ARGUMENTOS:
        valor = funcao(ARGUMENTOS[partes[0]])
    else:
        valor = funcao()

    for atributo in partes[1:]:
        valor = getattr(valor, atributo)

    if hasattr(valor, "current"):    # cpu_freq devolve (current, min, max)
        valor = valor.current

    if medida == "GB":
        valor = valor / GB
    elif medida == "MB":
        valor = valor / MB

    return round(valor, 2)


def pegar_parametro(id_equipamento, id_componente, id_comando):
    # A tabela leitura aponta para parametro (fkMetrica, fkEquipamento, fkComponente).
    # Cada comando (percentual, total, disponível...) tem o seu parametro, com o id do
    # comando guardado em parametro.metrica. É assim que se sabe qual métrica é cada leitura.
    cursor.execute(
        "SELECT id FROM parametro WHERE fkEquipamento = %s AND fkComponente = %s AND metrica = %s",
        (id_equipamento, id_componente, id_comando))
    resultado = cursor.fetchone()
    if resultado is not None:
        return resultado[0]

    cursor.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM parametro")
    novo_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO parametro (id, fkEquipamento, fkComponente, metrica) VALUES (%s, %s, %s, %s)",
        (novo_id, id_equipamento, id_componente, id_comando))
    return novo_id


def classificar(tipo, valor):
    # Os limites de RAM também estão em src/models/dashboardpedroModel.js (LIMITES_RAM).
    # Se mudar aqui, mude lá também.
    if tipo == "Ram":
        atencao, critico, bloqueio = 75, 85, 90
    elif tipo == "Disco" or tipo == "Processador":
        atencao, critico, bloqueio = 80, 90, 95
    else:
        return "Normal"

    if valor >= bloqueio:
        return "Bloqueio"
    elif valor >= critico:
        return "Crítico"
    elif valor >= atencao:
        return "Atenção"
    return "Normal"



def enviar_slack(mensagem):
    if not SLACK_WEBHOOK_URL:
        print("SLACK_WEBHOOK_URL não configurado.")
        return
    try:
        resp = requests.post(SLACK_WEBHOOK_URL, json={"text": mensagem}, timeout=5)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"Falha ao enviar para o Slack: {e}")



def alertar(tipo, mensagem):
    """Envia só se já passou o intervalo desde o último alerta desse tipo."""
    enviar_slack(mensagem)


# Processos que mais consomem RAM (alimenta o card da dashboard de RAM)

def top_processos(quantidade=5):
    # agrupa pelo nome (ex.: vários "postgres" viram um só) e soma a memória residente
    grupos = {}
    for proc in p.process_iter(["pid", "name", "memory_info"]):
        try:
            memoria = proc.info["memory_info"]
            if memoria is None:
                continue
            nome = proc.info["name"] or "desconhecido"
            mb = memoria.rss / MIB
            grupo = grupos.setdefault(nome, {"mb": 0.0, "instancias": 0, "pid": proc.info["pid"], "maior": 0.0})
            grupo["mb"] += mb
            grupo["instancias"] += 1
            if mb > grupo["maior"]:
                grupo["maior"] = mb
                grupo["pid"] = proc.info["pid"]
        except (p.NoSuchProcess, p.AccessDenied):
            continue

    ordenados = sorted(grupos.items(), key=lambda item: item[1]["mb"], reverse=True)
    return [(nome, g["pid"], g["instancias"], round(g["mb"], 1)) for nome, g in ordenados[:quantidade]]


def gravar_processos(id_equipamento):
    try:
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")   # mesmo horário nas 5 linhas = um "lote"
        for nome, pid, instancias, mb in top_processos():
            cursor.execute(
                "INSERT INTO processo_ram (fkEquipamento, nome, pid, instancias, mb, data_hora) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (id_equipamento, nome[:100], pid, instancias, mb, agora))
        # guarda só a última hora, para a tabela não crescer sem parar
        cursor.execute(
            "DELETE FROM processo_ram WHERE fkEquipamento = %s AND data_hora < DATE_SUB(%s, INTERVAL 1 HOUR)",
            (id_equipamento, agora))
    except Exception as erro:
        print(f"Não foi possível gravar os processos: {erro}")


# Comandos (métricas) disponíveis para um componente

def buscar_comandos(componente):
    cursor.execute(
        "SELECT cm.id, cm.descricao, cm.biblioteca, cm.comando, "
        "IF(cm.comando LIKE '%%percent%%', '%', u.medida) AS medida "
        "FROM comandos cm "
        "JOIN componente c ON c.id = %s "
        "JOIN unidade u ON u.id = c.fkUnidade "
        "WHERE cm.fkTipo = %s ORDER BY cm.id", (componente[0], componente[1]))
    return cursor.fetchall()


# Monitoramento: uma métrica, todas as métricas de um componente OU todas as de todos os componentes

def monitorar(id_equipamento, tarefas, nome):
    # tarefas = lista de (componente, comando): 1 item = uma métrica | vários = captura completa
    completo = len(tarefas) > 1
    parametros = {}         # (id do componente, id do comando) -> id do parametro
    status_anterior = {}    # (id do componente, id do comando) -> último status (só grava alerta quando muda)
    tem_ram = any(componente[2] == "Ram" for componente, _ in tarefas)
    ciclo = 0

    print(f"\nMonitorando {nome}. Pressione 'ctrl + c' para voltar ao menu.")
    while True:
        try:
            if GRAVAR_PROCESSOS and tem_ram and ciclo % CICLOS_PROCESSOS == 0:
                gravar_processos(id_equipamento)

            for tarefa in list(tarefas):
                componente, opcao = tarefa
                id_componente, tipo = componente[0], componente[2]
                id_comando, descricao, biblioteca, comando, medida = opcao
                chave = (id_componente, id_comando)
                rotulo = f"{tipo} - {descricao}"
                if completo and tipo == "Processador":   # a máquina tem 2 componentes desse tipo
                    rotulo = f"{tipo} ({componente[3]} {componente[4]}) - {descricao}"

                try:
                    valor = ler_valor(biblioteca, comando, medida)
                except Exception as erro:
                    if not completo:
                        raise
                    print(f"{rotulo}: indisponível nesta máquina ({erro}). Removida da captura.")
                    tarefas.remove(tarefa)
                    continue

                if chave not in parametros:   # só cria o parâmetro depois que a leitura funcionou
                    parametros[chave] = pegar_parametro(id_equipamento, id_componente, id_comando)

                cursor.execute(
                    "INSERT INTO leitura (fkEquipamento, fkComponente, fkMetrica, valor, data_hora) "
                    "VALUES (%s, %s, %s, %s, NOW())",
                    (id_equipamento, id_componente, parametros[chave], valor))
                id_leitura = cursor.lastrowid

                if medida == "%":    # a discretização só vale para percentual
                    status = classificar(tipo, valor)
                    print(f"{rotulo}: {valor} {medida} | {status}")
                    anterior = status_anterior.get(chave, "Normal")
                    if status != "Normal" and status != anterior:   # grava só quando o status muda
                        cursor.execute(
                            "INSERT INTO alerta (data_hora, leitura_id, categoria_alerta_id) VALUES (NOW(), %s, %s)",
                            (id_leitura, CATEGORIAS[status]))
                        alertar(componente, f":warning: [PACS-SRV-{id_equipamento:02d}] {componente[2]} {componente[3]} {componente[4]} em {valor:.1f}% (limite {status})")



                        #Terminar aqui
                    status_anterior[chave] = status
                else:
                    print(f"{rotulo}: {valor} {medida}")

            if len(tarefas) == 0:
                print("\nNenhuma métrica disponível para capturar.")
                break

            ciclo += 1
            t.sleep(INTERVALO_CAPTURA)
        except KeyboardInterrupt:
            print("\nMonitoramento interrompido. Voltando ao menu...")
            break
        except Exception as erro:
            print(f"\nNão foi possível monitorar {nome}: {erro}")
            break


def menu_monitorar(id_equipamento, ids):
    componentes = listar_componentes(ids)

    print("\nMONITORAR - escolha o componente")
    mostrar_componentes(componentes)
    componente = escolher(componentes)
    if componente is None:
        return

    opcoes = buscar_comandos(componente)

    if len(opcoes) == 0:
        print("\nNenhum comando cadastrado para este componente.")
        return

    print(f"\n{componente[2]} - o que monitorar")
    for i in range(len(opcoes)):
        print(f"{i + 1} - {opcoes[i][1]} ({opcoes[i][4]})")
    tudo = len(opcoes) + 1
    print(f"{tudo} - Capturar tudo (todas as métricas deste componente de uma vez)")
    print("0 - Voltar")

    escolha = input("Digite o que você quer: ").strip()
    if escolha == str(tudo):
        monitorar(id_equipamento, [(componente, o) for o in opcoes], f"{componente[2]} - captura completa")
    elif escolha.isdigit() and 1 <= int(escolha) <= len(opcoes):
        opcao = opcoes[int(escolha) - 1]
        monitorar(id_equipamento, [(componente, opcao)], f"{componente[2]} - {opcao[1]}")
    elif escolha != "0":
        print("\nOpção inválida.")


def monitorar_tudo(id_equipamento, ids):
    # todas as métricas de todos os componentes da máquina, no mesmo ciclo
    tarefas = []
    for componente in listar_componentes(ids):
        for opcao in buscar_comandos(componente):
            tarefas.append((componente, opcao))

    if len(tarefas) == 0:
        print("\nNenhum comando cadastrado para os componentes desta máquina.")
        return

    monitorar(id_equipamento, tarefas, "todos os componentes - captura completa")


# MENU PRINCIPAL

def menu_principal(id_equipamento):
    ids = verificar_componentes()
    if len(ids) == 0:
        print("\nNenhum componente da máquina pôde ser cadastrado.")
        return

    while True:
        print("\nMENU")
        print("1 - Monitorar componentes")
        print("2 - Capturar tudo (todas as métricas de todos os componentes)")
        print("3 - Sair")
        print("-----------------------------")

        opcao = input("Digite o que você quer: ").strip()

        if opcao == "1":
            menu_monitorar(id_equipamento, ids)
        elif opcao == "2":
            monitorar_tudo(id_equipamento, ids)
        elif opcao == "3":
            print("\nEncerrando programa...")
            break
        else:
            print("\nOpção inválida, digite 1, 2 ou 3.")


# LOGIN / CADASTRO

def menu_login(mac):
    while True:
        print("\nSeja Bem-Vindo ao Programa de Captura de Dados de Hardware!")
        print(f"MAC desta máquina: {mac}")
        print("1 - Login")
        print("2 - Cadastrar máquina")
        print("3 - Sair")
        print("-----------------------------")

        opcao = input("Digite o que você quer: ").strip()

        if opcao == "1":
            id_equipamento = buscar_equipamento(mac)
            if id_equipamento is not None:
                print("\nAcesso Liberado!")
                menu_principal(id_equipamento)
                break

            print("\nMáquina não cadastrada.")
            resposta = input("Deseja cadastrar agora? (s/n): ").strip().lower()
            if resposta == "s":
                cadastrar_maquina(mac)
        elif opcao == "2":
            cadastrar_maquina(mac)
        elif opcao == "3":
            print("\nAté a próxima!")
            break
        else:
            print("\nOpção inválida, digite um número de 1 a 3.")


try:
    mac = pegar_mac()
    if mac is None:
        print("Não foi possível identificar o MAC address desta máquina.")
    else:
        menu_login(mac)
finally:
    cursor.close()
    conexao.close()
