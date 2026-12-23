from __future__ import annotations

from openai import AsyncAzureOpenAI, AsyncOpenAI

from app.infrastructure.llm.openai_adapter import OpenAIExtractionAdapter


class AzureOpenAIExtractionAdapter(OpenAIExtractionAdapter):
    """LLMCurationPort backed by Azure AI Foundry (Azure OpenAI Service).

    Identical to OpenAIExtractionAdapter in behaviour — same tool-calling
    protocol, same prompt templates. The only differences are:
      - client is AsyncAzureOpenAI (endpoint + api_version instead of api_key alone)
      - `deployment` is the Azure deployment name, passed as the model parameter

    For embeddings, set AZURE_OPENAI_EMBEDDING_DEPLOYMENT to the name of your
    embedding deployment in Azure AI Foundry.  If that is not set, the adapter
    falls back to calling the OpenAI API directly with OPENAI_API_KEY.
    """

    def __init__(
        self,
        *,
        azure_endpoint: str,
        api_key: str,
        api_version: str,
        deployment: str,
        embedding_deployment: str = "",
        openai_api_key: str = "",
    ) -> None:
        client = AsyncAzureOpenAI(
            azure_endpoint=azure_endpoint,
            api_key=api_key,
            api_version=api_version,
        )
        super().__init__(api_key=api_key, model=deployment, client=client)
        self._azure_endpoint = azure_endpoint
        self._azure_api_key = api_key
        self._azure_api_version = api_version
        self._embedding_deployment = embedding_deployment
        self._openai_api_key = openai_api_key

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if self._embedding_deployment:
            emb_client = AsyncAzureOpenAI(
                azure_endpoint=self._azure_endpoint,
                api_key=self._azure_api_key,
                api_version=self._azure_api_version,
            )
            response = await emb_client.embeddings.create(
                model=self._embedding_deployment,
                input=texts,
                dimensions=self._EMBEDDING_DIMENSIONS,
            )
            return [item.embedding for item in sorted(response.data, key=lambda x: x.index)]

        if self._openai_api_key:
            openai_client = AsyncOpenAI(api_key=self._openai_api_key)
            response = await openai_client.embeddings.create(
                model=self.EMBEDDING_MODEL,
                input=texts,
                dimensions=self._EMBEDDING_DIMENSIONS,
            )
            return [item.embedding for item in sorted(response.data, key=lambda x: x.index)]

        raise ValueError(
            "No embedding configuration found for azure_openai provider. "
            "Set AZURE_OPENAI_EMBEDDING_DEPLOYMENT (Azure embedding deployment name) "
            "or OPENAI_API_KEY (fallback to OpenAI direct) in your .env file."
        )
