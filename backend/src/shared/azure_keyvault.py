"""Carga secretos desde Azure Key Vault e inyecta en os.environ al arrancar."""

import logging
import os

logger = logging.getLogger(__name__)


def cargar_secretos_azure() -> None:
    """Lee secretos de Key Vault y los inyecta en os.environ antes de que Settings se inicialice.

    No opera si VAULT_URL no está definido; no sobreescribe variables ya presentes.
    """
    vault_url = os.environ.get("VAULT_URL", "").strip()
    if not vault_url:
        return

    try:
        from azure.identity import DefaultAzureCredential
        from azure.keyvault.secrets import SecretClient
    except ImportError as exc:
        raise RuntimeError(
            "VAULT_URL configurado pero azure-identity / azure-keyvault-secrets no instalados."
        ) from exc

    credential = DefaultAzureCredential()
    client = SecretClient(vault_url=vault_url, credential=credential)

    try:
        propiedades = list(client.list_properties_of_secrets())
    except Exception as exc:
        raise RuntimeError(
            f"No se pudieron listar secretos de Key Vault ({vault_url}). "
            "Verifica VAULT_URL, AZURE_TENANT_ID, AZURE_CLIENT_ID y AZURE_CLIENT_SECRET."
        ) from exc

    cargados = 0
    for prop in propiedades:
        if not prop.enabled:
            continue
        try:
            secret = client.get_secret(prop.name)
        except Exception:
            logger.warning("No se pudo leer el secreto '%s'; se omite.", prop.name)
            continue

        # KEY-NAME → KEY_NAME para coincidir con el formato de pydantic-settings
        env_key = prop.name.upper().replace("-", "_")
        if env_key not in os.environ:
            os.environ[env_key] = secret.value or ""
            cargados += 1

    logger.info("Secretos cargados desde Azure Key Vault: %d", cargados)
