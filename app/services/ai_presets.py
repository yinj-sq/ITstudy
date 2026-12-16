# -*- coding: utf-8 -*-
"""AI 出站安全校验、视觉/生图模型预设与参数校验。

自 app.blueprints.ai 拆分的纯配置/校验模块；ai.py 继续 re-export 保持兼容。
"""
import base64
import ipaddress
import re
import socket
from urllib.parse import urlparse

from flask import current_app, has_app_context


_SSRF_CGNAT_NET = ipaddress.ip_network('100.64.0.0/10')

_IMAGE_DATA_RE = re.compile(
    r'^data:(image/(?:png|jpeg|jpg|webp));base64,([A-Za-z0-9+/=\s]+)$')
_AI_VISION_MAX_IMAGES = 3
_AI_VISION_MAX_EACH_BYTES = 4 * 1024 * 1024
_AI_VISION_MAX_TOTAL_BYTES = 8 * 1024 * 1024

# 主流服务商 OpenAI 兼容对话/视觉模型预设（2026-12 官方文档核对）。
# 只填地址/模型并开启图片理解，API Key 仍由管理员填写。
# 所有预设均为 OpenAI 兼容协议（provider='openai'）；Anthropic 原生协议仍可在
# 上方「服务商协议」中单独选择。
VISION_MODEL_PRESETS = (
    {
        'key': 'deepseek_flash',
        'label': 'DeepSeek Flash（V4.1 多模态）',
        'provider': 'openai',
        'api_url': 'https://api.deepseek.com',
        'model': 'deepseek-flash',
        'hint': ('DeepSeek 官方地址 + deepseek-flash 自动启用联网搜索/文件/语音全家桶，'
                 '支持 image_url 视觉输入；旧 deepseek-chat/deepseek-reasoner 已于 '
                 '2026-07-24 停用，纯文本可用 deepseek-v4-flash / deepseek-v4-pro。'),
    },
    {
        'key': 'qwen36_plus',
        'label': '通义千问 Qwen3.6-Plus（统一多模态）',
        'provider': 'openai',
        'api_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'model': 'qwen3.6-plus',
        'hint': ('阿里云百炼 OpenAI 兼容端点，支持文本/图像/视频输入；可选 qwen3.5-plus、'
                 'qwen3-vl-plus（视觉）、qwen3.5-flash。新业务空间请改用专属域名 '
                 'https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1，'
                 '模型/端点/Key 需同一地域。'),
    },
    {
        'key': 'glm_53_flash',
        'label': '智谱 GLM-5.3-Flash（原生多模态）',
        'provider': 'openai',
        'api_url': 'https://open.bigmodel.cn/api/paas/v4',
        'model': 'glm-5.3-flash',
        'hint': ('智谱 GLM-5 系列首个原生多模态模型（文本/图像/视频/文件，1M 上下文），'
                 'content 中使用 image_url 图片块；高速版 glm-5.3-flashx。注意 GLM-5.3 '
                 '纯文本版不支持图片输入。'),
    },
    {
        'key': 'glm_4v_flash',
        'label': '智谱 GLM-4V-Flash（免费视觉）',
        'provider': 'openai',
        'api_url': 'https://open.bigmodel.cn/api/paas/v4',
        'model': 'glm-4v-flash',
        'hint': '智谱免费图像理解模型，适合低成本图片问答。',
    },
    {
        'key': 'minimax_m31_flash',
        'label': 'MiniMax M3.1-Flash（原生多模态）',
        'provider': 'openai',
        'api_url': 'https://api.minimax.cn/v1',
        'model': 'MiniMax-M3.1-Flash',
        'hint': ('MiniMax 原生多模态（文本/图片/视频输入，1M 上下文），OpenAI 兼容 '
                 'image_url/video_url；国内站 api.minimax.cn/v1，国际站 api.minimax.io/v1'
                 '（密钥不通用）；另有 MiniMax-M3 / MiniMax-M4。'),
    },
    {
        'key': 'kimi_k31_pro',
        'label': 'Kimi K3.1-Pro（原生视觉）',
        'provider': 'openai',
        'api_url': 'https://api.moonshot.cn/v1',
        'model': 'kimi-k3.1-pro',
        'hint': ('月之暗面 Kimi 最新旗舰（1M 上下文，原生视觉，支持 reasoning_effort）；'
                 '国际站 https://api.moonshot.ai/v1（密钥与国内站不通用）；可选 kimi-k3 / '
                 'kimi-k2.6。图像输入要求 content 为数组并使用 base64 data URL。'),
    },
    {
        'key': 'step_37_flash',
        'label': '阶跃星辰 Step-3.7-Flash（多模态推理）',
        'provider': 'openai',
        'api_url': 'https://api.stepfun.com/v1',
        'model': 'step-3.7-flash',
        'hint': ('阶跃星辰高速多模态推理模型（图像/视频理解），国际站 '
                 'https://api.stepfun.ai/v1；另有 step-5 / step-5-preview / '
                 'step-3.5-flash。注意其文生图接口已于 2026-10-10 下线，生图请用其他服务商。'),
    },
    {
        'key': 'gemini_3_flash',
        'label': 'Google Gemini 3 Flash（原生视觉）',
        'provider': 'openai',
        'api_url': 'https://generativelanguage.googleapis.com/v1beta/openai',
        'model': 'gemini-3-flash-preview',
        'hint': ('Google Gemini OpenAI 兼容端点（Authorization: Bearer <API Key>）；'
                 '可选 gemini-3.1-pro-preview / gemini-3.1-flash-lite-preview；'
                 '图像输入使用 image_url data URL；Gemini 3 思考模型建议 temperature 保持 1.0。'),
    },
    {
        'key': 'gpt_52',
        'label': 'OpenAI GPT-5.2（文本+图像输入）',
        'provider': 'openai',
        'api_url': 'https://api.openai.com/v1',
        'model': 'gpt-5.2',
        'hint': ('OpenAI GPT-5.2 支持文本与图像输入（Chat Completions 兼容）；'
                 '可选 gpt-5.2-chat / gpt-5.2-pro；模型列表可点「获取模型列表」刷新。'),
    },
    {
        'key': 'agnes_30_pro',
        'label': 'Agnes 3.0 Pro（多模态网关）',
        'provider': 'openai',
        'api_url': 'https://apihub.agnes-ai.com/v1',
        'model': 'agnes-3.0-pro',
        'hint': ('Agnes AI OpenAI 兼容网关（文本/图像/视频输入，模型 ID 区分大小写）；'
                 '国内站 https://api.agnes-ai.cn/v1；可选 agnes-3.0-flash / agnes-2.5-pro'
                 '（agnes-2.5-flash 计划 2026-11-30 下线）。'),
    },
)

# 生图服务商预设（OpenAI Images 兼容 /images/generations，2026-12 文档核对）。
# 阶跃星辰（StepFun）文生图接口已于 2026-10-10 下线、Kimi 无公开文生图接口，
# 故不提供预设并在界面注明。
IMAGE_MODEL_PRESETS = (
    {
        'key': 'openai_gpt_image',
        'label': 'OpenAI GPT Image（2.5 Flare）',
        'api_url': 'https://api.openai.com/v1',
        'model': 'gpt-image-2.5-flare',
        'size': '1024x1024',
        'quality': 'high',
        'hint': ('GPT 图像模型只返回 b64_json 且不接受 response_format（本平台已按此'
                 '适配）；quality 可选 low/medium/high/auto；size 支持 1024x1024、'
                 '1536x1024、1024x1536 或 auto；gpt-image-1 已于 2026-10-23 停用，'
                 '可选 gpt-image-2.5-sunburst / gpt-image-2 / gpt-image-1.5。'),
    },
    {
        'key': 'qwen_image',
        'label': '通义千问 Qwen-Image 3.0 Pro',
        'api_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'model': 'qwen-image-3.0-pro',
        'size': '1024x1024',
        'quality': '',
        'hint': ('百炼 OpenAI 兼容图像接口：size 为 宽x高（512x512–2048x2048）；返回 '
                 'url（24 小时有效，本平台自动下载）；可选 qwen-image-3.0 / '
                 'qwen-image-2.1-pro / qwen-image-2.1-turbo。新业务空间请改用专属域名且'
                 '模型/端点/Key 需同地域。'),
    },
    {
        'key': 'glm_image',
        'label': '智谱 GLM-Image',
        'api_url': 'https://open.bigmodel.cn/api/paas/v4',
        'model': 'glm-image',
        'size': '1280x1280',
        'quality': 'hd',
        'hint': ('glm-image 返回临时 URL（本平台自动下载）；推荐尺寸 1280x1280 / '
                 '1568x1056 等，自定义需 512–2048 且为 32 的倍数；quality 固定 hd；'
                 '另有 cogview-4 / cogview-3-flash。'),
    },
    {
        'key': 'minimax_image',
        'label': 'MiniMax H3-Image',
        'api_url': 'https://api.minimax.cn/v1',
        'model': 'MiniMax-H3-Image',
        'size': '1024x1024',
        'quality': '',
        'hint': ('新版 OpenAI 兼容 /v1/images/generations（模型 MiniMax-H3-Image / '
                 'MiniMax-H3-Image-Highspeed，另支持 aspect_ratio/area 扩展字段）；'
                 '国际站 https://api.minimax.io/v1（密钥不通用）；旧 image-01 走原生 '
                 '/v1/image_generation，不在本平台支持范围。'),
    },
    {
        'key': 'gemini_image',
        'label': 'Google Gemini 图像（3.1 Flash Image）',
        'api_url': 'https://generativelanguage.googleapis.com/v1beta/openai',
        'model': 'gemini-3.1-flash-image',
        'size': '1024x1024',
        'quality': '',
        'hint': ('Gemini OpenAI 兼容图像接口要求 response_format=b64_json 且每次仅 1 张'
                 '（本平台已自动适配）；可选 gemini-3-pro-image-preview / '
                 'gemini-2.5-flash-image；size 由兼容层映射为宽高比。'),
    },
    {
        'key': 'agnes_image',
        'label': 'Agnes Image 2.5 Flash',
        'api_url': 'https://apihub.agnes-ai.com/v1',
        'model': 'agnes-image-2.5-flash',
        'size': '1K',
        'quality': '',
        'hint': ('Agnes AI OpenAI 兼容图像接口 /v1/images/generations（国内站 '
                 'https://api.agnes-ai.cn/v1）；可选 agnes-image-2.5-flash / '
                 'agnes-image-2.0-flash；尺寸支持 1K/2K/3K/4K 档位（也可填 宽x高），'
                 '具体扩展参数以官方文档为准。'),
    },
)


def _parse_chat_images(raw):
    """校验前端页面图片（data URL），返回 (images, error)。

    images = [{'mime','data_url','b64'}]。限制 3 张、单张 4MB、合计 8MB。
    """
    if raw is None:
        return [], None
    if not isinstance(raw, list):
        return [], '图片格式无效'
    images = []
    total = 0
    for item in raw[:_AI_VISION_MAX_IMAGES]:
        if not isinstance(item, str):
            return [], '图片格式无效'
        m = _IMAGE_DATA_RE.match(item.strip())
        if not m:
            return [], '图片格式无效（仅支持 png/jpeg/webp）'
        mime = 'image/jpeg' if m.group(1) == 'image/jpg' else m.group(1)
        b64 = re.sub(r'\s+', '', m.group(2))
        try:
            decoded = base64.b64decode(b64, validate=True)
        except Exception:
            return [], '图片数据无效'
        if len(decoded) > _AI_VISION_MAX_EACH_BYTES:
            return [], '单张图片不能超过 4MB'
        total += len(decoded)
        if total > _AI_VISION_MAX_TOTAL_BYTES:
            return [], '页面图片总大小不能超过 8MB'
        images.append({'mime': mime, 'b64': b64,
                       'data_url': f'data:{mime};base64,{b64}'})
    return images, None


_MODEL_RE = re.compile(r'^[A-Za-z0-9._:/+-]{1,200}$')

def _valid_model_name(value):
    """模型名校验：字符集白名单（字母/数字/._:/+-）+ 长度 ≤200，
    防止把注入文本/超长串写入模型配置。"""
    return isinstance(value, str) and bool(_MODEL_RE.match(value.strip()))


def _valid_api_url(value):
    """API 地址校验：必须 http/https 且长度 ≤500（SSRF 由 _is_safe_outbound_url 负责）。"""
    if not isinstance(value, str):
        return False
    value = value.strip()
    if len(value) > 500:
        return False
    return value.startswith(('http://', 'https://'))




def _is_safe_outbound_url(url):
    """校验学生自填的 AI api_url，阻断 SSRF 高危目标。

    默认仅允许公网。校内私网模型必须通过 STUDENT_AI_PRIVATE_HOSTS 显式白名单。
    始终拦截本机回环、链路本地（含云元数据）、未指定、多播、保留地址。
    管理端配置不经过此校验（可信，且可能指向本机 Ollama 等）。
    """
    import ipaddress
    try:
        parsed = urlparse(url or '')
    except Exception:
        return False
    if parsed.scheme not in ('http', 'https'):
        return False
    if parsed.username or parsed.password:
        return False
    host = parsed.hostname
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except Exception:
        return False
    if not infos:
        return False
    private_allowlist = (
        current_app.config.get('STUDENT_AI_PRIVATE_HOSTS', set())
        if has_app_context() else set()
    )
    private_allowlist = {_allowlist_host(item) for item in private_allowlist}
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        # IPv4-mapped IPv6（::ffff:x.x.x.x）按 IPv4 语义判定——
        # 映射地址的 is_loopback/is_private 恒为 False，不映射会绕过校验
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if (ip.is_loopback or ip.is_link_local or ip.is_unspecified
                or ip.is_multicast or ip.is_reserved):
            return False
        # CGNAT 100.64.0.0/10：is_private 不覆盖，显式拦截（硬拒绝，
        # 不进入下方白名单放行分支）
        if ip.version == 4 and ip in _SSRF_CGNAT_NET:
            return False
        if ip.is_private and host.lower() not in private_allowlist and str(ip) not in private_allowlist:
            return False
    return True


def _allowlist_host(item):
    """白名单条目归一化：剥离端口（deploy.conf 示例为 host:port 格式，
    此前比对用不含端口的 host/ip 对照含端口的原始条目，永远不匹配）。"""
    item = str(item).strip().lower()
    if item.startswith('[') and ']' in item:
        return item[1:item.index(']')]
    host, _, port = item.rpartition(':')
    if port.isdigit():
        return host
    return item


def _valid_session_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[A-Za-z0-9_-]{1,50}', value))
