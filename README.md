# monitoramento-python-hardware

Script Python para captura e monitoramento de dados de hardware (RAM, Disco, Processador), com alertas via Slack e registro em banco de dados MySQL.

---

## ⚙️ Como configurar após clonar

### 1. Criar e ativar o ambiente virtual

**Windows:**
```bash
python -m venv .venv
.venv\Scripts\activate
```

**Linux/macOS:**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

---

### 2. Instalar as dependências

```bash
pip install -r requirements.txt
```

---

### 3. Configurar as variáveis de ambiente

Copie o arquivo de exemplo e preencha com os seus dados:

**Windows:**
```bash
copy .env.example .env
```

**Linux/macOS:**
```bash
cp .env.example .env
```

Abra o arquivo `.env` e preencha:

```env
# Banco de dados
DB_HOST=localhost
DB_USER=seu_usuario
DB_PASSWORD=sua_senha
DB_DATABASE=magnasync

# Slack
SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...
```

> **⚠️ Nunca envie o arquivo `.env` para o GitHub.** Ele já está no `.gitignore`.

---

### 4. Executar o script

```bash
python script-captura-magnaSync.py
```
