from __future__ import annotations

import subprocess
from typing import Any

import httpx
from mcp.server import MCPServer

import mimetypes
import os
import uuid
import hmac
import uvicorn

from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse
from pathlib import Path

import boto3

mcp = MCPServer("Lobuma Instagram")

API_BASE = "https://graph.instagram.com/v25.0"


def _get_token() -> str:
    token = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "").strip()

    if not token:
        raise RuntimeError(
            "INSTAGRAM_ACCESS_TOKEN não configurado."
        )

    return token

def _api_get(
    endpoint: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:

    token = _get_token()

    headers = {
        "Authorization": f"Bearer {token}",
    }

    with httpx.Client(timeout=30) as client:
        response = client.get(
            f"{API_BASE}{endpoint}",
            headers=headers,
            params=params,
        )

        response.raise_for_status()

        return response.json()


def _api_post(
    endpoint: str,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:

    token = _get_token()

    headers = {
        "Authorization": f"Bearer {token}",
    }

    with httpx.Client(timeout=60) as client:
        response = client.post(
            f"{API_BASE}{endpoint}",
            headers=headers,
            data=data,
        )

        response.raise_for_status()

        return response.json()


R2_BUCKET = os.environ.get(
    "R2_BUCKET",
    "lobuma-instagram-media",
)

def _get_r2_client():
    access_key = os.environ.get("R2_ACCESS_KEY_ID")
    secret_key = os.environ.get("R2_SECRET_ACCESS_KEY")
    endpoint = os.environ.get("R2_ENDPOINT")

    if not all([access_key, secret_key, endpoint]):
        raise RuntimeError(
            "Credenciais do Cloudflare R2 não configuradas."
        )

    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
    )

def _get_r2_client():
    local = os.environ["LOCALAPPDATA"]

    access_key = _read_secure_file(
        os.path.join(
            local,
            "Lobuma",
            "r2-access-key.enc",
        )
    )

    secret_key = _read_secure_file(
        os.path.join(
            local,
            "Lobuma",
            "r2-secret-key.enc",
        )
    )

    endpoint = Path(
        local,
        "Lobuma",
        "r2-endpoint.txt",
    ).read_text(
        encoding="utf-8"
    ).strip()

    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
    )


@mcp.tool()
def instagram_list_posts(limit: int = 10) -> list[dict[str, Any]]:
    """
    Retorna as publicações mais recentes da Lobuma.

    limit deve estar entre 1 e 25.
    """

    limit = max(1, min(limit, 25))

    result = _api_get(
        "/me/media",
        {
            "fields": (
                "id,"
                "caption,"
                "media_type,"
                "permalink,"
                "timestamp"
            ),
            "limit": limit,
        },
    )

    return result.get("data", [])
@mcp.tool()
def instagram_get_post_insights(media_id: str) -> dict[str, Any]:
    """
    Retorna métricas de desempenho de uma publicação do Instagram.

    Use o ID retornado por instagram_list_posts.
    """

    metrics = (
        "reach,"
        "views,"
        "likes,"
        "comments,"
        "shares,"
        "saved,"
        "total_interactions"
    )

    return _api_get(
        f"/{media_id}/insights",
        {
            "metric": metrics,
        },
    )


@mcp.tool()
def instagram_get_comments(
    media_id: str,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """
    Retorna comentários de uma publicação do Instagram.

    Use o ID retornado por instagram_list_posts.
    """

    limit = max(1, min(limit, 100))

    result = _api_get(
        f"/{media_id}/comments",
        {
            "fields": "id,text,username,timestamp,like_count",
            "limit": limit,
        },
    )

    return result.get("data", [])

@mcp.tool()
def instagram_get_account_insights(
    period: str = "day",
) -> dict[str, Any]:
    """
    Retorna métricas gerais da conta profissional do Instagram.

    period pode ser:
    day
    week
    days_28
    month
    """

    allowed_periods = {
        "day",
        "week",
        "days_28",
        "month",
    }

    if period not in allowed_periods:
        raise ValueError(
            "period deve ser day, week, days_28 ou month"
        )

    profile = _api_get(
        "/me",
        {
            "fields": "id,username",
        },
    )

    user_id = profile["id"]

    metrics = [
        "reach",
        "profile_views",
        "views",
        "follower_count",
    ]

    results = {}

    for metric in metrics:
        try:
            response = _api_get(
                f"/{user_id}/insights",
                {
                    "metric": metric,
                    "period": period,
                },
            )

            results[metric] = {
                "status": "ok",
                "data": response.get("data", []),
            }

        except httpx.HTTPStatusError as exc:
            results[metric] = {
                "status": "error",
                "http_status": exc.response.status_code,
                "message": exc.response.text,
            }

    return {
        "username": profile.get("username"),
        "period": period,
        "metrics": results,
    }

@mcp.tool()
def instagram_prepare_image_post(
    image_url: str,
    caption: str = "",
) -> dict[str, Any]:
    """
    Prepara uma publicação de imagem no Instagram.

    Esta função NÃO publica o conteúdo.
    Ela apenas cria o container necessário para uma publicação futura.

    image_url precisa ser uma URL HTTPS pública acessível pela Meta.
    """

    profile = _api_get(
        "/me",
        {
            "fields": "id,username",
        },
    )

    user_id = profile["id"]

    result = _api_post(
        f"/{user_id}/media",
        {
            "image_url": image_url,
            "caption": caption,
        },
    )

    return {
        "status": "prepared_not_published",
        "username": profile.get("username"),
        "creation_id": result.get("id"),
        "caption": caption,
        "image_url": image_url,
        "published": False,
    }

@mcp.tool()
def instagram_prepare_local_image_post(
    local_path: str,
    caption: str = "",
) -> dict[str, Any]:
    """
    Envia uma imagem local ao armazenamento temporário
    e prepara uma publicação no Instagram.

    NÃO publica a postagem.
    """

    path = Path(local_path).expanduser()

    if not path.exists():
        raise FileNotFoundError(
            f"Arquivo não encontrado: {path}"
        )

    content_type, _ = mimetypes.guess_type(path.name)

    if content_type not in {
        "image/jpeg",
        "image/png",
    }:
        raise ValueError(
            "A imagem precisa ser JPG, JPEG ou PNG."
        )

    s3 = _get_r2_client()

    object_key = (
        f"instagram/"
        f"{uuid.uuid4().hex}-"
        f"{path.name}"
    )

    s3.upload_file(
        str(path),
        R2_BUCKET,
        object_key,
        ExtraArgs={
            "ContentType": content_type,
        },
    )

    try:
        image_url = s3.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": R2_BUCKET,
                "Key": object_key,
            },
            ExpiresIn=3600,
        )

        profile = _api_get(
            "/me",
            {
                "fields": "id,username",
            },
        )

        result = _api_post(
            f"/{profile['id']}/media",
            {
                "image_url": image_url,
                "caption": caption,
            },
        )

        return {
            "status": "prepared_not_published",
            "username": profile.get("username"),
            "creation_id": result.get("id"),
            "object_key": object_key,
            "published": False,
        }

    except Exception:
        s3.delete_object(
            Bucket=R2_BUCKET,
            Key=object_key,
        )
        raise

@mcp.tool()
def instagram_get_container_status(
    creation_id: str,
) -> dict[str, Any]:
    """
    Verifica o estado de um container criado para publicação.

    Esta função NÃO publica nada.
    """

    result = _api_get(
        f"/{creation_id}",
        {
            "fields": "id,status_code,status",
        },
    )

    return {
        "creation_id": result.get("id"),
        "status_code": result.get("status_code"),
        "status": result.get("status"),
        "ready_to_publish": (
            result.get("status_code") == "FINISHED"
        ),
    }

@mcp.tool()
def instagram_publish_container(
    creation_id: str,
    confirmation: str,
) -> dict[str, Any]:
    """
    Publica definitivamente um container no Instagram.

    Esta função altera o perfil público.

    Só execute quando o usuário tiver solicitado explicitamente
    a publicação.

    confirmation deve ser exatamente:
    PUBLICAR AGORA
    """

    if confirmation != "PUBLICAR AGORA":
        raise ValueError(
            'Publicação bloqueada. '
            'confirmation deve ser exatamente "PUBLICAR AGORA".'
        )

    status = _api_get(
        f"/{creation_id}",
        {
            "fields": "id,status_code,status",
        },
    )

    if status.get("status_code") != "FINISHED":
        return {
            "published": False,
            "creation_id": creation_id,
            "reason": "container_not_ready",
            "status_code": status.get("status_code"),
            "status": status.get("status"),
        }

    profile = _api_get(
        "/me",
        {
            "fields": "id,username",
        },
    )

    result = _api_post(
        f"/{profile['id']}/media_publish",
        {
            "creation_id": creation_id,
        },
    )

    return {
        "published": True,
        "username": profile.get("username"),
        "creation_id": creation_id,
        "media_id": result.get("id"),
    }

@mcp.tool()
def instagram_prepare_local_carousel_post(
    folder_path: str,
    caption: str = "",
) -> dict[str, Any]:
    """
    Prepara um carrossel de imagens locais para publicação no Instagram.

    As imagens são ordenadas pelo nome do arquivo.
    Exemplo:
    01-capa.png
    02-slide.png
    03-slide.png

    Esta função NÃO publica o carrossel.
    """

    folder = Path(folder_path).expanduser()

    if not folder.exists():
        raise FileNotFoundError(
            f"Pasta não encontrada: {folder}"
        )

    if not folder.is_dir():
        raise ValueError(
            "folder_path precisa apontar para uma pasta."
        )

    allowed_extensions = {
        ".jpg",
        ".jpeg",
        ".png",
    }

    files = sorted(
        [
            p
            for p in folder.iterdir()
            if p.is_file()
            and p.suffix.lower() in allowed_extensions
        ],
        key=lambda p: p.name.lower(),
    )

    if len(files) < 2:
        raise ValueError(
            "O carrossel precisa ter pelo menos 2 imagens."
        )

    if len(files) > 10:
        raise ValueError(
            "A API do Instagram aceita no máximo "
            "10 itens por carrossel."
        )

    profile = _api_get(
        "/me",
        {
            "fields": "id,username",
        },
    )

    user_id = profile["id"]

    s3 = _get_r2_client()

    child_ids = []
    object_keys = []

    try:
        for index, path in enumerate(files, start=1):

            content_type, _ = mimetypes.guess_type(path.name)

            if content_type not in {
                "image/jpeg",
                "image/png",
            }:
                raise ValueError(
                    f"Formato não suportado: {path.name}"
                )

            object_key = (
                f"instagram/carousel/"
                f"{uuid.uuid4().hex}-"
                f"{path.name}"
            )

            object_keys.append(object_key)

            s3.upload_file(
                str(path),
                R2_BUCKET,
                object_key,
                ExtraArgs={
                    "ContentType": content_type,
                },
            )

            image_url = s3.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": R2_BUCKET,
                    "Key": object_key,
                },
                ExpiresIn=3600,
            )

            child_result = _api_post(
                f"/{user_id}/media",
                {
                    "image_url": image_url,
                    "is_carousel_item": "true",
                },
            )

            child_id = child_result.get("id")

            if not child_id:
                raise RuntimeError(
                    f"Não foi possível criar o slide {index}."
                )

            child_ids.append(child_id)

        carousel_result = _api_post(
            f"/{user_id}/media",
            {
                "media_type": "CAROUSEL",
                "children": ",".join(child_ids),
                "caption": caption,
            },
        )

        return {
            "status": "prepared_not_published",
            "username": profile.get("username"),
            "creation_id": carousel_result.get("id"),
            "slides": len(files),
            "files": [p.name for p in files],
            "child_ids": child_ids,
            "object_keys": object_keys,
            "published": False,
        }

    except Exception:
        for object_key in object_keys:
            try:
                s3.delete_object(
                    Bucket=R2_BUCKET,
                    Key=object_key,
                )
            except Exception:
                pass

        raise

class BearerAuthMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        expected_token = os.environ.get("MCP_AUTH_TOKEN")

        if not expected_token:
            response = JSONResponse(
                {"error": "MCP_AUTH_TOKEN não configurado"},
                status_code=500,
            )
            return await response(scope, receive, send)

        headers = {
            key.decode("latin1").lower(): value.decode("latin1")
            for key, value in scope.get("headers", [])
        }

        authorization = headers.get("authorization", "")

        if not authorization.startswith("Bearer "):
            response = JSONResponse(
                {"error": "Unauthorized"},
                status_code=401,
            )
            return await response(scope, receive, send)

        supplied_token = authorization[7:]

        if not hmac.compare_digest(
            supplied_token,
            expected_token,
        ):
            response = JSONResponse(
                {"error": "Unauthorized"},
                status_code=401,
            )
            return await response(scope, receive, send)

        await self.app(scope, receive, send)

transport_security = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=[
        "lobuma-instagram-mcp-cloud-production.up.railway.app",
        "lobuma-instagram-mcp-cloud-production.up.railway.app:*",
        "127.0.0.1:*",
        "localhost:*",
    ],
    allowed_origins=[
        "https://lobuma-instagram-mcp-cloud-production.up.railway.app",
        "https://lobuma-instagram-mcp-cloud-production.up.railway.app:*",
        "http://127.0.0.1:*",
        "http://localhost:*",
    ],
)

mcp_http_app = mcp.streamable_http_app(
    json_response=True,
    stateless_http=True,
    streamable_http_path="/mcp",
    host="0.0.0.0",
    transport_security=transport_security,
)

app = BearerAuthMiddleware(mcp_http_app)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=port,
    )