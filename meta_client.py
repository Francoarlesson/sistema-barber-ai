import os
from typing import Any, Optional

import httpx
from dotenv import load_dotenv

from formatacao_whatsapp import limpar_formatacao_whatsapp

load_dotenv(".env")

META_GRAPH_VERSION = os.getenv("META_GRAPH_VERSION", "v22.0").strip()
META_GRAPH_BASE_URL = os.getenv("META_GRAPH_BASE_URL", "https://graph.facebook.com").rstrip("/")
MAX_MIDIA_BYTES = int(os.getenv("MAX_MIDIA_BYTES", str(10 * 1024 * 1024)))  # 10 MB


class MetaAPIError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None, error_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


class MetaCloudClient:
    def __init__(
        self,
        graph_version: str = META_GRAPH_VERSION,
        base_url: str = META_GRAPH_BASE_URL,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        sync_transport: Optional[httpx.BaseTransport] = None,
    ):
        self.graph_version = graph_version.strip("/")
        self.base_url = f"{base_url.rstrip('/')}/{self.graph_version}"
        self._transport = transport
        self._sync_transport = sync_transport

    @staticmethod
    def _headers(access_token: str, json_body: bool = True) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {access_token}"}
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    @staticmethod
    def _normalizar_numero(destino: str) -> str:
        return "".join(ch for ch in str(destino or "") if ch.isdigit())

    @staticmethod
    def _tratar_resposta(resp: httpx.Response) -> dict[str, Any]:
        try:
            data = resp.json()
        except Exception:
            data = {"raw": resp.text}

        if resp.status_code >= 400:
            err = data.get("error") if isinstance(data, dict) else None
            msg = err.get("message") if isinstance(err, dict) else str(data)
            code = err.get("code") if isinstance(err, dict) else None
            raise MetaAPIError(
                f"Meta Graph HTTP {resp.status_code}: {msg}",
                status_code=resp.status_code,
                error_code=code,
            )
        return data if isinstance(data, dict) else {"data": data}

    async def enviar_texto(
        self,
        phone_number_id: str,
        access_token: str,
        destino: str,
        texto: str,
    ) -> dict[str, Any]:
        texto_limpo = limpar_formatacao_whatsapp(texto)
        numero = self._normalizar_numero(destino)
        if not numero:
            raise MetaAPIError("Número de destino inválido para envio via Meta.")

        url = f"{self.base_url}/{phone_number_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": numero,
            "type": "text",
            "text": {
                "preview_url": False,
                "body": texto_limpo[:4096],
            },
        }
        async with httpx.AsyncClient(timeout=20.0, transport=self._transport) as client:
            resp = await client.post(url, headers=self._headers(access_token), json=payload)
        return self._tratar_resposta(resp)

    def enviar_texto_sync(
        self,
        phone_number_id: str,
        access_token: str,
        destino: str,
        texto: str,
    ) -> dict[str, Any]:
        texto_limpo = limpar_formatacao_whatsapp(texto)
        numero = self._normalizar_numero(destino)
        if not numero:
            raise MetaAPIError("Número de destino inválido para envio via Meta.")

        url = f"{self.base_url}/{phone_number_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": numero,
            "type": "text",
            "text": {
                "preview_url": False,
                "body": texto_limpo[:4096],
            },
        }
        with httpx.Client(timeout=20.0, transport=self._sync_transport) as client:
            resp = client.post(url, headers=self._headers(access_token), json=payload)
        return self._tratar_resposta(resp)

    async def enviar_template(
        self,
        phone_number_id: str,
        access_token: str,
        destino: str,
        template_name: str,
        language_code: str = "pt_BR",
        body_params: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        numero = self._normalizar_numero(destino)
        if not numero:
            raise MetaAPIError("Número de destino inválido para envio de template.")

        template_obj: dict[str, Any] = {
            "name": template_name.strip(),
            "language": {"code": (language_code or "pt_BR").strip()},
        }
        if body_params:
            template_obj["components"] = [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": str(p)[:1024]} for p in body_params],
                }
            ]

        url = f"{self.base_url}/{phone_number_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "to": numero,
            "type": "template",
            "template": template_obj,
        }
        async with httpx.AsyncClient(timeout=20.0, transport=self._transport) as client:
            resp = await client.post(url, headers=self._headers(access_token), json=payload)
        return self._tratar_resposta(resp)

    async def marcar_como_lida(
        self,
        phone_number_id: str,
        access_token: str,
        message_id: str,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/{phone_number_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
        }
        async with httpx.AsyncClient(timeout=10.0, transport=self._transport) as client:
            resp = await client.post(url, headers=self._headers(access_token), json=payload)
        return self._tratar_resposta(resp)

    async def verificar_conexao(
        self,
        phone_number_id: str,
        access_token: str,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/{phone_number_id}"
        params = {"fields": "id,display_phone_number,verified_name,quality_rating"}
        async with httpx.AsyncClient(timeout=15.0, transport=self._transport) as client:
            resp = await client.get(url, headers=self._headers(access_token, json_body=False), params=params)
        return self._tratar_resposta(resp)

    async def baixar_midia(
        self,
        media_id: str,
        access_token: str,
    ) -> tuple[bytes, str]:
        meta_url = f"{self.base_url}/{media_id}"
        async with httpx.AsyncClient(timeout=25.0, transport=self._transport) as client:
            info_resp = await client.get(meta_url, headers=self._headers(access_token, json_body=False))
            info = self._tratar_resposta(info_resp)

            download_url = info.get("url")
            if not download_url:
                raise MetaAPIError("Meta não retornou URL de download da mídia.")

            mime_type = str(info.get("mime_type") or "application/octet-stream").split(";")[0].strip().lower()
            file_size = info.get("file_size")
            if isinstance(file_size, int) and file_size > MAX_MIDIA_BYTES:
                raise MetaAPIError("Arquivo de mídia excede o limite permitido.")

            bin_resp = await client.get(download_url, headers=self._headers(access_token, json_body=False))
            if bin_resp.status_code >= 400:
                raise MetaAPIError(f"Falha ao baixar mídia na Meta (HTTP {bin_resp.status_code}).", status_code=bin_resp.status_code)

            conteudo = bin_resp.content
            if len(conteudo) > MAX_MIDIA_BYTES:
                raise MetaAPIError("Arquivo de mídia excede o limite permitido.")

            header_mime = bin_resp.headers.get("content-type")
            if mime_type == "application/octet-stream" and header_mime:
                mime_type = header_mime.split(";")[0].strip().lower()

            return conteudo, mime_type
