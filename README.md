# bot_tendencia

Bot de trading direcional de curtíssimo prazo.
- **Feed de sinal**: Binance (websocket público)
- **Venue de execução**: Hyperliquid Perp
- **Deploy**: VM AWS Singapura
- **V1**: Um ativo (ETH/BTC), uma posição por vez, paper-first

---

## Estratégia

Detecta micropressão direcional na Binance (imbalance, microprice offset, trade flow) e abre posição direcional na Hyperliquid Perp com TP/SL/timeout curtos.

---

## Estrutura

```
src/
  config.py           # Variáveis de ambiente, validação, defaults
  state.py            # Estado centralizado do bot
  binance_feed.py     # Websocket Binance (bookTicker + aggTrade)
  hyperliquid_client.py  # REST Hyperliquid (book, ordens, posição)
  signal_engine.py    # Features + scoring + classificação
  risk_manager.py     # Todos os checks de risco e cooldown
  execution_engine.py # Abertura/fechamento, reconciliação
  telemetry.py        # Logs SQLite por ciclo e por trade
  main.py             # Loop principal, bootstrap, graceful shutdown

scripts/
  run_paper.sh        # Roda em paper mode
  run_live.sh         # Roda em live mode (com proteções)
  healthcheck.sh      # Checa saúde do serviço
  service_ctl.sh      # start/stop/restart/logs

infra/
  terraform/          # Localiza VM existente na AWS
  deploy/
    deploy.sh         # Publica via SSH/rsync
    install_service.sh
    bot-tendencia.service  # systemd
    env.template

tests/
  test_signal_engine.py
  test_risk_manager.py
  test_config.py
  test_state.py
```

---

## Configuração rápida

```bash
cp .env.example .env
# Edite .env com seus valores
```

Variáveis obrigatórias no modo live:
- `HL_PRIVATE_KEY`
- `HL_ACCOUNT_ADDRESS`
- `LIVE_MODE=true`
- `LIVE_MODE_CONFIRMED=yes_i_know`

---

## Rodar local

### Paper mode (seguro, sem ordens reais)

```bash
python3 -m venv venv
source venv/bin/activate   # Linux/Mac
# venv\Scripts\activate    # Windows
pip install -r requirements.txt

# Via script
bash scripts/run_paper.sh

# Ou direto
LIVE_MODE=false python -m src.main
```

### Live mode

```bash
# Certifique-se que .env tem LIVE_MODE=true e LIVE_MODE_CONFIRMED=yes_i_know
bash scripts/run_live.sh
```

---

## Testes

```bash
pytest tests/ -v
```

---

## Deploy na AWS

### 1. Configure Terraform

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
# Edite com instance_id, ssh_user, ssh_private_key_path
terraform init
terraform plan
terraform output   # pega o IP e o comando de deploy
```

### 2. Deploy

```bash
bash infra/deploy/deploy.sh <HOST> <SSH_USER> <SSH_KEY_PATH> /opt/bot_tendencia
```

O script faz:
1. Sincroniza código via rsync
2. Copia `.env`
3. Cria venv e instala dependências
4. Instala e habilita serviço systemd
5. Reinicia o serviço

### 3. Verificar

```bash
ssh ubuntu@<HOST>
sudo systemctl status bot-tendencia
sudo journalctl -u bot-tendencia -f
```

---

## Controle do serviço

```bash
bash scripts/service_ctl.sh start
bash scripts/service_ctl.sh stop
bash scripts/service_ctl.sh restart
bash scripts/service_ctl.sh status
bash scripts/service_ctl.sh tail      # logs ao vivo
```

---

## Kill switch

Para parar o bot imediatamente (zera posição e encerra):

```bash
# Na VM:
touch /opt/bot_tendencia/KILL_SWITCH

# Ou via SSH:
ssh ubuntu@<HOST> "touch /opt/bot_tendencia/KILL_SWITCH"
```

Remova o arquivo para permitir reinício:
```bash
rm /opt/bot_tendencia/KILL_SWITCH
```

---

## Ver logs

```bash
# Logs do systemd
sudo journalctl -u bot-tendencia -n 200
sudo journalctl -u bot-tendencia -f

# Logs de telemetria (SQLite)
sqlite3 data/telemetry.db "SELECT * FROM trades ORDER BY id DESC LIMIT 20;"
sqlite3 data/telemetry.db "SELECT trade_id, side, entry_px_filled, exit_px, net_pnl_estimated, exit_reason FROM trades ORDER BY id DESC LIMIT 10;"

# PnL do dia
sqlite3 data/telemetry.db "SELECT SUM(net_pnl_estimated) as daily_pnl, COUNT(*) as trades FROM trades WHERE entry_time > strftime('%s', date('now'));"
```

---

## Checklist de segurança antes de ir live

- [ ] Rodou paper mode por pelo menos 1 dia sem erros
- [ ] Revisou logs de telemetria: slippage, hold_ms, pnl por trade
- [ ] Confirmou saldo disponível na Hyperliquid
- [ ] Configurou `MAX_DAILY_LOSS_USD` conservador
- [ ] Configurou `TRADE_SIZE_USD` pequeno para começo
- [ ] Testou kill switch manualmente
- [ ] Confirmou que `LIVE_MODE=true` e `LIVE_MODE_CONFIRMED=yes_i_know`
- [ ] Deploy feito com `.env` real na VM
- [ ] Serviço systemd rodando e com restart automático
- [ ] Healthcheck passando
- [ ] Sabe como ver logs ao vivo via journalctl
- [ ] Sabe como parar o serviço de emergência

---

## Parâmetros chave (defaults conservadores)

| Parâmetro | Default | Descrição |
|---|---|---|
| `TRADE_SIZE_USD` | 50 | Tamanho de cada trade |
| `TP_BPS` | 6 | Take profit em bps |
| `SL_BPS` | 4 | Stop loss em bps |
| `MAX_HOLD_MS` | 5000 | Timeout de posição (5s) |
| `MAX_DAILY_LOSS_USD` | 20 | Para o bot no dia |
| `MAX_CONSECUTIVE_LOSSES` | 3 | Cooldown após 3 losses |
| `MAX_CHASE_BPS` | 3 | Não entra se HL já andou |
| `LONG_SCORE_THRESHOLD` | 3.0 | Score mínimo para entrar long |

---

## Arquitetura de sinais

Cada feature vira pontuação parcial. Total máximo: ~4.5 pontos.

| Feature | Long contribui se | Short contribui se |
|---|---|---|
| `imbalance_top` | ≥ 0.15 | ≤ -0.15 |
| `microprice_offset_bps` | ≥ 0.5 | ≤ -0.5 |
| `short_term_mid_delta` | ≥ 0.5 bps | ≤ -0.5 bps |
| `short_term_mid_slope` | positivo | negativo |
| `trade_delta` | ≥ 0.2 | ≤ -0.2 |

Threshold padrão para entrada: **3.0 pontos** com confirmação de **300ms**.
