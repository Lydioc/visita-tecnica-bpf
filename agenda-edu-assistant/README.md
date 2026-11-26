# Assistente Agenda Edu

Lê as notificações do Agenda Edu no seu Android, usa Claude para identificar as
que pedem uma ação (comprar material, assinar autorização, pagar, etc.) e manda
lembretes no Telegram.

```
Agenda Edu (notificação) → Tasker/MacroDroid → POST /notif → Claude → Telegram
```

## 1. Telegram
1. No Telegram, fale com **@BotFather** → `/newbot` → guarde o token.
2. Mande qualquer mensagem para o seu bot e abra
   `https://api.telegram.org/bot<TOKEN>/getUpdates` para achar o `chat.id`.

## 2. Servidor
Precisa estar acessível pelo celular (VPS, Fly.io, Render, Railway, ou um PC em
casa com Tailscale). Com Docker:

```bash
cp .env.example .env   # preencha
docker build -t agenda-edu .
docker run -d --restart=always --env-file .env -p 8080:8080 -v agenda-data:/data agenda-edu
```
Sem Docker: `pip install -r requirements.txt && export $(cat .env | xargs) && python server.py`.
Use HTTPS na frente (o próprio provedor ou Caddy) pois o token trafega no header.

Teste:
```bash
curl -X POST https://SEU-SERVIDOR/notif -H "X-Token: SEU_TOKEN" \
  -d '{"title":"Escola","text":"Sexta teremos festa junina. Enviar uma travessa de doce até quinta."}'
```

## 3. Android (MacroDroid, grátis)
1. Dê permissão de **acesso a notificações** ao MacroDroid.
2. Gatilho: *Notificação recebida* → app **Agenda Edu**.
3. Ação: *Requisição HTTP* → POST `https://SEU-SERVIDOR/notif`,
   header `X-Token: SEU_TOKEN`, `Content-Type: application/json`, corpo:
   `{"title":"{notification_title}","text":"{notification}"}`
4. Desative a otimização de bateria para o MacroDroid.

(No Tasker: perfil *Event → UI → Notification* + ação *HTTP Request*.)

## Comandos no Telegram
- `/pendentes` — lista tarefas abertas
- `/feito N` — marca como concluída

Lembretes automáticos: na véspera e na manhã do prazo (`REMIND_HOUR`), e todo dia
se estiver atrasada ou sem prazo.

## Limites
- A notificação do celular às vezes vem truncada; mensagens longas podem perder
  detalhes. Abra o app para ver o texto completo quando o lembrete for vago.
- Só vê o que gerar notificação no celular.
