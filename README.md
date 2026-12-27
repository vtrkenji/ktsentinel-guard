# ktsentinel-guard
[![CI](https://github.com/vtrkenji/ktsentinel-guard/actions/workflows/ci.yml/badge.svg)](https://github.com/vtrkenji/ktsentinel-guard/actions/workflows/ci.yml)

Detecção de movimento em câmeras RTSP com alertas FCM (Linux)

Daemon `sentinel-guard`: lê o RTSP das câmeras (stream secundário quando existir), detecta
movimento (OpenCV MOG2), confirma pessoa (MobileNet-SSD) e, no perfil Segurança, só envia push FCM
em tripwire ou loitering. Sem o modelo de pessoa **não há aviso** (fail-closed). Tópico
`sentinel_<32 hex>`, título `kTsentinel - Casa` (mesmo formato do firmware ESP32).

Câmeras novas (Varanda e as próximas) cadastram-se na página do **notebook**, aba **Câmeras**:
mesmo DVR + canal, ou URL RTSP. Zonas (área de scan, ignore, tripwire, loiter) desenham-se na aba
**Zonas**, numa foto JPEG — não no celular e não em vídeo ao vivo, para não gastar CPU extra.
O app Flutter só opera o alarme depois.

## Docker / Podman
O Guard roda em container com config e dados fora da imagem (`/config`, `/data`).

- **Notebook (produção):** na primeira vez no notebook, instale o engine: `./scripts/docker-note-install.sh`
  (sudo; depois `newgrp docker` ou logout/login). Da máquina de dev: `scripts/docker-note.sh sync-up`, ou no
  notebook `./scripts/docker-note.sh up`. Sobe o olho (`127.0.0.1:8770`) e o Guard (rede host, porta 8765),
  volumes `~/.config/ktsentinel-guard` + `~/.local/share/ktsentinel-guard`. Volta ao systemd: `./scripts/docker-note.sh down`.
  A imagem do Guard fixa `opencv-python-headless<5`.
- **Teste local:** `scripts/docker-up.sh --build` com `docker/runtime/config/config.toml` (não use junto com o Guard na 8765).
- **Olho (YOLO):** container separado `compose.eye.yaml` na porta 8770. O Guard continua com MOG2, tripwire e FCM; só pede as caixas de pessoa ao olho (`person_eye_url` ou `SENTINEL_EYE_URL`). Trocar/treinar o modelo não rebuilda o Guard. Comparar com as fotos: `scripts/eye-bench.py`.

## Instalação (notebook)
Atalho: baixe `ktsentinel-guard-linux.tar.gz` em Releases, extraia e rode `./scripts/install.sh`.
Instala só em `$HOME` (venv + unit systemd --user). Em Fedora Silverblue/Kinoite/Bazzite e outros
sistemas com `/usr` somente leitura, o script baixa o OpenCV via pip — não use `dnf`/`apt`.

Manual:
```
python3 -m venv ~/.local/share/ktsentinel-guard/venv
~/.local/share/ktsentinel-guard/venv/bin/pip install . opencv-python-headless
mkdir -p ~/.config/ktsentinel-guard && chmod 700 ~/.config/ktsentinel-guard
cp packaging/config.example.toml ~/.config/ktsentinel-guard/config.toml && chmod 600 ~/.config/ktsentinel-guard/config.toml
# chave de service account do Firebase: copie para ~/.config/ktsentinel-guard/fcm-service-account.json (chmod 600)
cp packaging/sentinel-guard.service ~/.config/systemd/user/ && systemctl --user enable --now sentinel-guard
```
Se o OpenCV já vier do sistema (Debian/Fedora tradicional), pode criar o venv com
`--system-site-packages` e omitir `opencv-python-headless`. Sem `ensurepip`:
`python3 -m venv --without-pip VENV` e `curl -fsSL https://bootstrap.pypa.io/get-pip.py | VENV/bin/python`.

## Comandos
`sentinel-guard [--config PATH] <cmd>`: `run`, `check-config`, `gen-topic`, `test-fcm [--dry-run]`,
`notify TEXTO`, `test-camera [id]`, `events [--since]`, `status`, `arm`, `disarm`, `list-cameras`, `test-notification`, `reload-config`.

Com o Guard no ar, câmera offline por 90 s ou olho de pessoa fora por 60 s manda push `kind=health`.
Quando volta, manda outro aviso. Queda curta de stream não avisa.

Validar FCM: `check-config` → `test-fcm --dry-run` (validate_only, nada é entregue) → `test-fcm` (chega no app).

## Regras e eventos
Movimento vira um *evento* (início/fim no horário local, igual ao relógio do DVR). Com
`require_person` + `behavior_only` (padrão no `config.example.toml`) o push só sai em tripwire/loiter
com pessoa; o resto fica no histórico com o motivo (`sem_pessoa`, `so_registro`, cooldown, limite).
`notify = false` = calibrar (sem push). Aba **Câmeras** para incluir outra câmera; aba **Zonas**
(ou `test-camera`) para desenhar. Câmeras extras ficam em `cameras.json` (perm 600), fora do git.

## Socket
`$XDG_RUNTIME_DIR/ktsentinel-guard.sock` (600), JSON por linha: `{"id":1,"cmd":"status","args":{}}` →
`{"id":1,"ok":true,"result":{...}}`. Comandos: status, arm, disarm, list_cameras, 
test_notification, reload_config, list_events{limit,since}, add_camera, update_camera, delete_camera.

## Testes
`pip install -e .[dev] opencv-python-headless && pytest`. Integração com stream falso:
`scripts/fake_rtsp.sh` (precisa de mediamtx + ffmpeg).

**Segredos nunca vão para o git**: config.toml, chave FCM e credenciais RTSP ficam só em `~/.config/ktsentinel-guard/`.

## API HTTP (controle remoto, opcional)

Desligada por padrão. Para ativar, adicione ao config:

```toml
[api]
enabled = true
bind = "127.0.0.1"   # use o IP do Tailscale/LAN; nunca exponha na internet
port = 8765
```

Gere o token com `sentinel-guard gen-token` (grava `~/.config/ktsentinel-guard/api-token`, perm 600) e envie
`Authorization: Bearer <token>`. Rotas: `GET /v1/status` (inclui `warnings`, estado das câmeras, modelo de
pessoa, `internet` e saúde do olho), `GET /v1/cameras`, `POST /v1/arm`, `POST /v1/disarm`, `POST /v1/test-notification`,
`GET /v1/events?limit=&since=`, `GET /v1/snapshot?id=N&kind=peak|start`, `GET /v1/preview?id=N` (um JPEG),
`POST /v1/cameras`, `PUT /v1/cameras/{id}`, `DELETE /v1/cameras/{id}`, `PUT /v1/cameras/{id}/geometry`.

## Filtro de pessoa

`scripts/download_models.sh` baixa o MobileNet-SSD (~23 MB) para `~/.local/share/ktsentinel-guard/models`.
Com `[detection] person_filter = true`, o modelo confirma pessoa quando há movimento. Se o arquivo do
modelo faltar, o daemon **não desliga o filtro**: nenhum push até `download_models.sh`.
`require_person = true` ignora carros/animais/sombras (`reason = sem_pessoa`).

## Tripwire e loitering

Por câmera, com `person_filter` ligado (veja `packaging/config.example.toml`). Roda o detector de pessoas
~2x/s, rastreia cada pessoa (pé = base da caixa) e gera eventos `kind = tripwire` (cruzou a linha, na direção
configurada) ou `kind = loiter` (ficou `loiter_seconds` na cena/zona). Cada tipo tem cooldown próprio e conta
no limite de notificações por hora.

## Ver snapshots e histórico pelo navegador

Com `[api]` habilitado, no notebook abra `http://<ip-do-notebook>:8765/` — neste PC não pede token. De fora (DuckDNS) o token (`~/.config/ktsentinel-guard/api-token`) é pedido uma vez e fica no navegador.
O indicador **ON/OFF** no topo mostra se está vigindo agora (verde), armado fora da agenda (âmbar) ou
desarmado (cinza). **Início**: câmeras online e sensores. **Câmeras**: adicionar, testar, editar ou remover; no mesmo
DVR informe só o canal. **Zonas**: foto do stream (não live) para desenhar scan, ignore, tripwire e
loiter de cada câmera. **Agenda**: dias e horários. **Eventos**: histórico.
**Ajustes**: avisos, sensibilidade, retenção. Câmeras extras gravam `cameras.json`; zonas gravam
`geometry.json` (sobrepõem o TOML). O token fica só na sessão do navegador.

Para acessar de fora de casa sem expor nada na internet: instale o Tailscale no notebook (`sudo tailscale up`)
e no celular, e troque `bind` para o IP Tailscale do notebook (`tailscale ip -4`) ou `0.0.0.0` com firewall.
As fotos continuam só no notebook; nada é enviado a serviços de nuvem.

### Acesso de fora via DuckDNS (HTTPS)

`scripts/setup_https.sh [dominio] [porta=8443]` instala o Caddy (sem root) no notebook, obtém o certificado
Let's Encrypt por DNS-01 e faz proxy para a API. O token do DuckDNS é pedido no seu terminal e fica só em
`~/.config/ktsentinel-guard/duckdns.env` (600). Depois encaminhe no roteador a porta externa 8443 para o notebook
e abra `https://<dominio>:8443/`. A API bloqueia por 5 min o IP que errar o token 5 vezes (o IP real vem do
cabeçalho `X-Forwarded-For` do proxy local). Observação: o token do DuckDNS vale para todos os seus domínios.
