from formatacao_whatsapp import limpar_formatacao_whatsapp
import os
from typing import Any, Optional

import httpx
from dotenv import load_dotenv

load_dotenv()

EVOLUTION_API_URL = os.getenv("EVOLUTION_API_URL", "http://localhost:8080").rstrip("/")
EVOLUTION_API_KEY = os.getenv("EVOLUTION_API_KEY", "")


class EvolutionError(Exception):
    pass


class EvolutionClient:
    def __init__(self, base_url: str = EVOLUTION_API_URL, api_key: str = EVOLUTION_API_KEY):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def _headers(self) -> dict[str, str]:
        return {
            "apikey": self.api_key,
            "Content-Type": "application/json",
        }

    async def _request(self, method: str, path: str, payload: Optional[dict] = None) -> Any:
        url = f"{self.base_url}{path}"
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.request(method, url, headers=self._headers(), json=payload)
        try:
            data = resp.json()
        except Exception:
            data = {"raw": resp.text}
        if resp.status_code >= 400:
            raise EvolutionError(f"Evolution HTTP {resp.status_code}: {data}")
        return data

    async def status_conexao(self, instancia: str) -> dict:
        try:
            data = await self._request("GET", f"/instance/connectionState/{instancia}")
            estado = (
                data.get("instance", {}).get("state")
                or data.get("state")
                or "desconhecido"
            )
            return {"existe": True, "estado": estado, "conectado": estado == "open", "detalhes": data}
        except EvolutionError as exc:
            if "404" in str(exc):
                return {"existe": False, "estado": "nao_criada", "conectado": False}
            raise

    async def criar_instancia(
        self,
        instancia: str,
        webhook_url: Optional[str] = None,
        webhook_secret: Optional[str] = None,
    ) -> dict:
        payload: dict[str, Any] = {
            "instanceName": instancia,
            "integration": "WHATSAPP-BAILEYS",
            "qrcode": True,
            "groupsIgnore": True,
        }
        if webhook_url:
            webhook_cfg: dict[str, Any] = {
                "url": webhook_url,
                "byEvents": False,
                "base64": False,
                "events": ["MESSAGES_UPSERT"],
            }
            if webhook_secret:
                webhook_cfg["headers"] = {"X-Webhook-Secret": webhook_secret}
            payload["webhook"] = webhook_cfg
        return await self._request("POST", "/instance/create", payload)

    async def configurar_webhook(
        self,
        instancia: str,
        webhook_url: str,
        webhook_secret: Optional[str] = None,
    ) -> dict:
        webhook_cfg: dict[str, Any] = {
            "enabled": True,
            "url": webhook_url,
            "webhookByEvents": False,
            "webhookBase64": False,
            "events": ["MESSAGES_UPSERT"],
        }
        if webhook_secret:
            webhook_cfg["headers"] = {"X-Webhook-Secret": webhook_secret}
        payload = {"webhook": webhook_cfg}
        return await self._request("POST", f"/webhook/set/{instancia}", payload)

    async def obter_qrcode(self, instancia: str) -> dict:
        return await self._request("GET", f"/instance/connect/{instancia}")

    async def desconectar(self, instancia: str) -> dict:
        return await self._request("DELETE", f"/instance/logout/{instancia}")

    async def excluir_instancia(self, instancia: str) -> dict:
        try:
            await self.desconectar(instancia)
        except Exception:
            pass
        return await self._request("DELETE", f"/instance/delete/{instancia}")

    async def enviar_texto(self, instancia: str, numero: str, texto: str) -> dict:
        texto = limpar_formatacao_whatsapp(texto)
        payload = {
            "number": numero,
            "text": texto,
        }
        return await self._request("POST", f"/message/sendText/{instancia}", payload)

    async def obter_base64_midia(
        self,
        instancia: str,
        message_key: dict,
        convert_to_mp4: bool = False,
    ) -> dict:
        payload = {
            "message": {"key": message_key},
            "convertToMp4": convert_to_mp4,
        }
        return await self._request(
            "POST",
            f"/chat/getBase64FromMediaMessage/{instancia}",
            payload,
        )

    async def configurar_settings(self, instancia: str, groups_ignore: bool = True) -> dict:
        payload = {
            "rejectCall": False,
            "msgCall": "",
            "groupsIgnore": groups_ignore,
            "alwaysOnline": False,
            "readMessages": False,
            "readStatus": False,
            "syncFullHistory": False,
        }
        return await self._request("POST", f"/settings/set/{instancia}", payload)
