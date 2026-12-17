# Gravô?

Replay de lances em quadras: uma câmera IP grava o tempo todo, o atleta aperta um botão e o lance (30 s antes + 5 s depois, no tênis) vira um clipe para assistir e compartilhar.

Este repositório começa pelo **agente da quadra** (`edge/`), que roda num Raspberry Pi.

## Como funciona

```
Câmera IP (RTSP, H.264) ──► ffmpeg -c copy ──► buffer em RAM (segmentos de 2 s, últimos 2 min)
                                                     │
Botão no GPIO17 ─┐                                   ▼
Painel / trigger ┴──► espera 5 s ──► junta os segmentos da janela ──► clipe .mp4 na fila
                                                                          │
                                                           uploader (tenta de novo se a internet cair)
                                                                          ▼
                                                    modo "local": /var/lib/gravo/done
                                                    modo "api":   URL assinada na nuvem
```

- O vídeo **não é recodificado** no Pi (`-c copy`), por isso um Raspberry Pi 3B dá conta de 1 câmera.
- O buffer fica em **tmpfs** (RAM) para não gastar o cartão SD.
- Marca d'água fica fora do Pi (no player ou na nuvem).

## Hardware do protótipo (tênis)

| Item | Observação |
|---|---|
| Raspberry Pi 3B + fonte 2,5 A + cartão SD 16–32 GB | Raspberry Pi OS Lite 64‑bit (Bookworm) |
| Câmera IP com RTSP | Configurar em **H.264** (não H.265), 1080p, 25–30 fps, ~4 Mbps. Obturador 1/500 ou mais rápido em quadra aberta |
| Botão arcade | Entre o **GPIO17 (pino 11)** e o **GND (pino 9)**. Usa o pull‑up interno, sem resistor |
| Cabo de rede | Pi e câmera no mesmo switch (PoE para a câmera, se ela suportar) |

Posição da câmera no tênis: centralizada atrás de uma linha de fundo, a 4–6 m de altura, enquadrando a quadra inteira. Botão perto do banco ou do poste da rede.

## Instalação no Pi

1. Grave o **Raspberry Pi OS Lite 64‑bit** com o Raspberry Pi Imager. Ative SSH e configure usuário e Wi‑Fi (ou use cabo).
2. Descubra a URL RTSP da câmera e teste no seu computador:
   ```bash
   ffprobe -rtsp_transport tcp "rtsp://usuario:senha@192.168.1.50:554/stream1"
   ```
   O resultado deve mostrar `Video: h264`. Fixe o IP da câmera no roteador.
3. No Pi:
   ```bash
   sudo apt-get install -y git
   git clone https://github.com/sergiolbj/gravo.git
   cd gravo/edge
   sudo ./deploy/install.sh
   ```
   O script instala `ffmpeg`, `gpiozero` e `requests`, cria o usuário `gravo`, monta o buffer em RAM (`/mnt/gravo-buffer`, 256 MB), copia o código para `/opt/gravo/edge` e ativa o serviço `gravo-edge`.
4. Abra o **painel** no navegador do celular ou do computador, na mesma rede: `http://IP-DO-PI:8080` (o instalador mostra o endereço no final). Não é preciso editar arquivos.

## Painel de configuração

| Parte | O que dá para fazer |
|---|---|
| Câmera | Colar a URL RTSP, **testar a conexão** (mostra codec, resolução e fps e avisa se não for H.264 ou se tiver menos de 25 fps) e ver a **imagem atual** da câmera |
| Lance | Segundos antes e depois do botão, intervalo mínimo entre apertos, e **gravar um lance de teste** |
| Horário de funcionamento | Início e fim da gravação **por dia da semana**, dias fechados, horários que passam da meia-noite (ex.: 18:00 às 02:00), fuso horário e **gravar agora por 1 h ou 3 h** fora do horário |
| Quadra e botão | Nome da quadra, ligar/desligar o botão físico, pino GPIO e estado do botão |
| Envio dos clipes | Guardar no Pi (teste) ou enviar para a nuvem (URL da API e token), fila e erros |
| Gravação contínua | Estado do ffmpeg, segundos no buffer, idade do último segmento, reconexões e último erro |
| Acesso ao painel | Senha (usuário `admin`) e porta |
| Últimos clipes | Assistir e baixar os clipes |
| Registro | Últimas linhas de log |

### Horário de funcionamento

Por padrão a quadra grava das 06:00 às 23:00 todos os dias, no fuso `America/Sao_Paulo`. Fora do horário:
- o ffmpeg para e o buffer na RAM é apagado (nada fica gravado);
- o botão e o “Gravar lance de teste” não geram clipe, e o painel mostra “Fora do horário · abre …”;
- a fila de envio continua funcionando, para mandar os clipes que ficaram pendentes.

Se houver um jogo fora do horário, use **Gravar agora por 1 h** (ou 3 h). A gravação forçada não fica salva: se o Pi reiniciar, vale o horário normal. Para gravar 24 h, desmarque “Gravar só no horário de funcionamento”.

As mudanças valem na hora ao clicar em **Salvar**: trocar a câmera reinicia só a gravação, e trocar o pino do botão religa o botão. Só a porta do painel exige reiniciar o serviço. Os segredos (token e senha) nunca voltam para o navegador.

> Defina uma senha logo no primeiro acesso. Sem senha, qualquer pessoa na mesma rede Wi‑Fi pode mudar a configuração.

## Testando

- **Botão:** aperte e, uns 8 s depois, o clipe aparece em “Últimos clipes” no painel.
- **Sem botão:** use “Gravar lance de teste” no painel, ou `curl -X POST http://IP-DO-PI:8080/trigger` (com `-u admin:SENHA` se houver senha).
- **Saúde:** `curl http://IP-DO-PI:8080/health`
- **Ver o buffer:** `ls -l /mnt/gravo-buffer`
- **Copiar um clipe para o computador:** `scp pi@IP-DO-PI:/var/lib/gravo/done/*.mp4 .`

Testes automáticos (precisam de `ffmpeg` e `pytest`; não precisam de câmera nem de Pi). Para abrir o painel no seu computador sem Pi: `cd edge && python3 -m gravo_edge --dev /tmp/gravo.toml` e acesse `http://localhost:8080`.

```bash
cd edge
python3 -m pytest -q
```

## Arquivo de configuração

O painel grava tudo em `/etc/gravo/config.toml` (modo 600, dono `gravo`). Só edite à mão se o painel não abrir; o modelo está em `edge/config.example.toml`. Principais campos:

| Campo | Padrão | Para quê |
|---|---|---|
| `court_id` | — | Identifica a quadra |
| `camera.rtsp_url` | — | Endereço da câmera |
| `camera.buffer_seconds` | 120 | Quanto vídeo fica guardado na RAM |
| `clip.pre_seconds` / `post_seconds` | 30 / 5 | Janela do lance (tênis) |
| `clip.cooldown_seconds` | 10 | Ignora apertos repetidos |
| `upload.mode` | `local` | `local` guarda no Pi; `api` envia para a nuvem |
| `web.password` | vazio | Senha do painel (usuário `admin`) |
| `schedule.mon` … `schedule.sun` | `06:00-23:00` | Horário de cada dia; vazio = fechado |
| `schedule.timezone` | `America/Sao_Paulo` | Fuso do horário |

## Envio para a nuvem (modo `api`)

Quando o backend existir, o agente usa este contrato:

1. `POST {api_url}/clips/upload-url` com os metadados do clipe (JSON) e `Authorization: Bearer {device_token}` → `{"upload_url": "..."}`
2. `PUT upload_url` com o MP4
3. `POST {api_url}/clips/{clip_id}/complete`

O arquivo só é apagado do Pi depois do passo 3. Se falhar, tenta de novo com espera crescente (até 5 min).

## Próximos passos

- Backend (Supabase + Cloudflare R2) com o contrato acima.
- Página do atleta (PWA) aberta pelo QR code da quadra.
- Sinal de vida do Pi para o painel da arena (na nuvem).
