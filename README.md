# FileShare

Site simples para enviar arquivos direto para o servidor. Múltipla seleção, arrastar e soltar,
envio em pedaços com retomada (arquivos de qualquer tamanho).

## Publicar a imagem

    ./deploy.sh

## Rodar no servidor

    docker network create wms-network   # só se ainda não existir
    docker compose up -d

Acesse `http://servidor:8090`. Os arquivos aparecem em `./uploads`.

Em `http://servidor:8090/arquivos` dá para acompanhar os envios em andamento e baixar os
arquivos recebidos (exige `ADMIN_PASSWORD`).

## Configuração (arquivo `.env` ao lado do docker-compose.yml)

| Variável | Padrão | Para quê |
|---|---|---|
| `UPLOAD_DIR` | `./uploads` | Pasta do servidor que recebe os arquivos |
| `UPLOAD_PASSWORD` | vazio | Exige senha para enviar. **Use se o site for exposto à internet** |
| `ADMIN_PASSWORD` | vazio | Senha da página `/arquivos`. Vazio deixa a página desativada |
| `PUID` / `PGID` | `0` | Usuário dono dos arquivos |

Envios incompletos ficam em `uploads/.partial` e são apagados após 7 dias.
Atrás de um proxy reverso, o limite de corpo deve ser de pelo menos 17 MB
(nginx: `client_max_body_size 20m;`).
