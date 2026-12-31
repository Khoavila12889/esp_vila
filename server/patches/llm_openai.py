import httpx
import openai
from openai.types import CompletionUsage
from config.logger import setup_logging
from core.utils.util import check_model_key
from core.providers.llm.base import LLMProviderBase
from urllib.parse import urlparse

TAG = __name__
logger = setup_logging()

# 需要禁用思考模式的平台域名及其对应参数（默认关闭思考模式）
THINKING_DISABLED_DOMAINS = {
    "aliyuncs.com": {"enable_thinking": False},
    "deepseek.com": {"thinking": {"type": "disabled"}},
    "bigmodel.cn": {"thinking": {"type": "disabled"}},
    "moonshot.cn": {"thinking": {"type": "disabled"}},
    "volces.com": {"thinking": {"type": "disabled"}},
    "modelarts-maas.com": {"thinking": {"type": "disabled"}},
}

# 域名规则的模型名豁免表: 强制思考模型不接受该参数注入(如 MaaS glm-5.3 传 thinking 必 400)
THINKING_DISABLED_MODEL_EXCLUSIONS = {
    "modelarts-maas.com": ("glm-5.3",),
}


def _dialogue_has_tool_signature(dialogue):
    """检查对话历史中是否存在带 thought_signature 的 tool_calls。

    Gemini 3 要求后续轮次原样回传 thought_signature；但 OpenAI SDK 在
    序列化 messages 时会过滤掉 tool_calls 里的 extra_content 字段，
    因此这类请求需要改走 extra_body 覆盖 messages，确保签名到达服务端。
    """
    try:
        for msg in dialogue or []:
            if not isinstance(msg, dict):
                continue
            for tc in msg.get("tool_calls") or []:
                if isinstance(tc, dict) and tc.get("extra_content"):
                    return True
    except Exception:
        return False
    return False


class LLMProvider(LLMProviderBase):
    def __init__(self, config):
        self.model_name = config.get("model_name")
        # 可选实例级思考强度: off/disabled/none/disable | low/medium/high | 空/其他=按域名默认
        self.thinking_mode = str(config.get("thinking") or "").strip().lower()
        self.api_key = config.get("api_key")
        if "base_url" in config:
            self.base_url = config.get("base_url")
        else:
            self.base_url = config.get("url")
        
        timeout_config = config.get("timeout")
        if isinstance(timeout_config, dict):
            # 细粒度超时配置
            custom_timeout = httpx.Timeout(
                pool=timeout_config.get("pool", 2.0),
                connect=timeout_config.get("connect", 3.0),
                write=timeout_config.get("write", 5.0),
                read=timeout_config.get("read", 60.0)
            )
        elif isinstance(timeout_config, (int, float)) and timeout_config > 0:
            # 兼容旧的单一超时配置（整数或浮点数）
            custom_timeout = httpx.Timeout(timeout_config)
        else:
            # Avoid 300s hang on stalled upstream routes while still allowing long replies
            custom_timeout = httpx.Timeout(pool=2.0, connect=3.0, write=5.0, read=25.0)

        param_defaults = {
            "max_tokens": int,
            "temperature": lambda x: round(float(x), 1),
            "top_p": lambda x: round(float(x), 1),
            "frequency_penalty": lambda x: round(float(x), 1),
        }

        for param, converter in param_defaults.items():
            value = config.get(param)
            try:
                setattr(
                    self,
                    param,
                    converter(value) if value not in (None, "") else None,
                )
            except (ValueError, TypeError):
                setattr(self, param, None)

        logger.debug(
            f"意图识别参数初始化: {self.temperature}, {self.max_tokens}, {self.top_p}, {self.frequency_penalty}"
        )

        model_key_msg = check_model_key("LLM", self.api_key)
        if model_key_msg:
            logger.bind(tag=TAG).error(model_key_msg)
        self.client = openai.OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=custom_timeout)

    @staticmethod
    def normalize_dialogue(dialogue):
        """自动修复 dialogue 中缺失 content 的消息"""
        for msg in dialogue:
            if "role" in msg and "content" not in msg:
                msg["content"] = ""
        return dialogue

    def _is_reasoning_no_temp_model(self) -> bool:
        m = (self.model_name or "").lower()
        base = m.split("/", 1)[-1]
        return base.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))

    def _is_openai_official(self) -> bool:
        return (urlparse(self.base_url or "").hostname or "").lower() == "api.openai.com"

    def _prepare_request_params(self, request_params):
        """Normalize params for official OpenAI Chat Completions streaming.

        GPT-6 Luna: no temperature/top_p/frequency_penalty/thinking;
        max_tokens becomes max_completion_tokens; reasoning_effort=none
        for lowest voice latency. Gemini/9Router params stay unchanged.
        """
        if self._is_openai_official() or (self.model_name or "").lower() == "gpt-6-luna":
            for k in ("temperature", "top_p", "frequency_penalty", "thinking"):
                request_params.pop(k, None)
            if request_params.get("max_tokens") is not None:
                request_params["max_completion_tokens"] = request_params.pop("max_tokens")
            request_params["reasoning_effort"] = "none"
            extra = request_params.get("extra_body") or {}
            extra.pop("thinking", None)
            extra.pop("messages", None)
            if extra:
                request_params["extra_body"] = extra
            else:
                request_params.pop("extra_body", None)
            # Strip Gemini thought_signature extras OpenAI would reject.
            clean = []
            for msg in request_params.get("messages") or []:
                if isinstance(msg, dict) and msg.get("tool_calls"):
                    msg = dict(msg)
                    msg["tool_calls"] = [
                        {k: v for k, v in tc.items() if k != "extra_content"} if isinstance(tc, dict) else tc
                        for tc in msg["tool_calls"]
                    ]
                clean.append(msg)
            request_params["messages"] = clean
        return request_params

    def _apply_thinking_disabled(self, request_params: dict):
        """思考模式控制: 实例配置(thinking)优先, 否则按域名默认表"""
        if self._is_reasoning_no_temp_model():
            # OpenAI gpt-5 / o-series rejects temperature and thinking payload params
            request_params.pop("temperature", None)
            return
        mode = getattr(self, "thinking_mode", "")
        if mode in ("keep", "passthrough", "default"):
            # 不干预: 既不发 thinking 参数也不查域名表(适用于强制思考/拒绝该参数的模型, 如 MaaS glm-5.3)
            return
        if mode == "minimal":
            request_params.setdefault("extra_body", {}).update({"reasoning_effort": "minimal"})
            logger.bind(tag=TAG).info("思考强度=minimal: reasoning_effort 已设置(实例配置)")
            return
        if mode in ("off", "disabled", "none", "disable"):
            request_params.setdefault("extra_body", {}).update({"thinking": {"type": "disabled"}})
            logger.bind(tag=TAG).info("思考强度=off: 已禁用思考模式(实例配置)")
            return
        if mode in ("low", "medium", "high"):
            request_params.setdefault("extra_body", {}).update(
                {"reasoning_effort": mode, "thinking": {"type": "enabled"}})
            logger.bind(tag=TAG).info(f"思考强度={mode}: reasoning_effort 已设置(实例配置)")
            return
        parsed_url = urlparse(self.base_url)
        domain = parsed_url.netloc
        model_name = (self.model_name or "").lower()
        for disabled_domain, params in THINKING_DISABLED_DOMAINS.items():
            if disabled_domain not in domain:
                continue
            exclusions = THINKING_DISABLED_MODEL_EXCLUSIONS.get(disabled_domain, ())
            if any(ex in model_name for ex in exclusions):
                logger.bind(tag=TAG).info(
                    f"域名 {domain} 命中禁思考规则, 但模型 {self.model_name} 强制思考且拒绝该参数, 跳过注入")
                break
            request_params.setdefault("extra_body", {}).update(params)
            logger.bind(tag=TAG).info(f"为域名 {domain} 禁用思考模式，参数: {params}")
            break

    def response(self, session_id, dialogue, **kwargs):
        dialogue = self.normalize_dialogue(dialogue)

        request_params = {
            "model": self.model_name,
            "messages": dialogue,
            "stream": True,
        }

        # 添加可选参数,只有当参数不为None时才添加
        optional_params = {
            "max_tokens": kwargs.get("max_tokens", self.max_tokens),
            "temperature": kwargs.get("temperature", self.temperature),
            "top_p": kwargs.get("top_p", self.top_p),
            "frequency_penalty": kwargs.get("frequency_penalty", self.frequency_penalty),
        }

        for key, value in optional_params.items():
            if value is not None:
                request_params[key] = value

        # 禁用思考模式
        self._apply_thinking_disabled(request_params)

        # 回传 Gemini thought_signature：SDK 会过滤 tool_calls.extra_content，
        # 用 extra_body 覆盖 messages，确保签名原样到达 Gemini，避免 400
        if _dialogue_has_tool_signature(dialogue):
            request_params.setdefault("extra_body", {})["messages"] = dialogue

        self._prepare_request_params(request_params)
        responses = self.client.chat.completions.create(**request_params)

        is_active = True
        try:            
            for chunk in responses:
                try:
                    delta = chunk.choices[0].delta if getattr(chunk, "choices", None) else None
                    content = getattr(delta, "content", "") if delta else ""
                except IndexError:
                    content = ""
                if content:
                    if "<think>" in content:
                        is_active = False
                        content = content.split("<think>")[0]
                    if "</think>" in content:
                        is_active = True
                        content = content.split("</think>")[-1]
                    if is_active:
                        yield content
        finally:
            responses.close()

    def response_with_functions(self, session_id, dialogue, functions=None, **kwargs):
        dialogue = self.normalize_dialogue(dialogue)

        request_params = {
            "model": self.model_name,
            "messages": dialogue,
            "stream": True,
            "tools": functions,
        }

        optional_params = {
            "max_tokens": kwargs.get("max_tokens", self.max_tokens),
            "temperature": kwargs.get("temperature", self.temperature),
            "top_p": kwargs.get("top_p", self.top_p),
            "frequency_penalty": kwargs.get("frequency_penalty", self.frequency_penalty),
        }

        for key, value in optional_params.items():
            if value is not None:
                request_params[key] = value

        # 禁用思考模式
        self._apply_thinking_disabled(request_params)

        # 回传 Gemini thought_signature：SDK 会过滤 tool_calls.extra_content，
        # 用 extra_body 覆盖 messages，确保签名原样到达 Gemini，避免 400
        if _dialogue_has_tool_signature(dialogue):
            request_params.setdefault("extra_body", {})["messages"] = dialogue

        self._prepare_request_params(request_params)
        stream = self.client.chat.completions.create(**request_params)

        try:
            for chunk in stream:
                if getattr(chunk, "choices", None):
                    delta = chunk.choices[0].delta
                    content = getattr(delta, "content", "")
                    tool_calls = getattr(delta, "tool_calls", None)
                    yield content, tool_calls
                elif isinstance(getattr(chunk, "usage", None), CompletionUsage):
                    usage_info = getattr(chunk, "usage", None)
                    logger.bind(tag=TAG).info(
                        f"Token 消耗：输入 {getattr(usage_info, 'prompt_tokens', '未知')}，"
                        f"输出 {getattr(usage_info, 'completion_tokens', '未知')}，"
                        f"共计 {getattr(usage_info, 'total_tokens', '未知')}"
                    )
        finally:
            stream.close()
