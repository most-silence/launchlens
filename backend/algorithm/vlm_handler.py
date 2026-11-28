
import logging
import json
import random
import asyncio
import aiohttp
import base64
from typing import List, Tuple, Union
from PIL import Image
import io
import config


def _normalize_chat_endpoint(url: str) -> str:
    """
    把 VLM 基地址规范化为 OpenAI 兼容的 chat/completions 完整端点。

    设置页填写的是 base_url（如 https://api.stepfun.com/step_plan/v1），
    此前直接 POST 基地址会 404。已带 /chat/completions 的地址原样返回；
    其它情况统一补 /chat/completions。
    """
    url = (url or "").strip().rstrip("/")
    if not url:
        return url
    if url.endswith("/chat/completions"):
        return url
    return url + "/chat/completions"

class VLMHandler:
    """
    VLM 处理器
    
    """

    def __init__(self, max_concurrent: int = None, temperature: float = 0.6):
        """
        初始化VLM处理器
        
        Args:
            max_concurrent: 最大并发数
            temperature: 温度
        """
        try:
            # VLM 供应商对并发敏感（实测 10 并发触发大量 429），默认收敛到 4
            import os as _os
            self.max_concurrent = max_concurrent if max_concurrent else int(
                _os.getenv("VIDEO_DEVOUR_VLM_CONCURRENCY", "4"))
            self.temperature = temperature
            
            # 多模型容错列表：优先 settings 自定义列表，未配置时用单模型兜底
            from backend.algorithm.settings_store import parse_model_endpoints, load_settings
            endpoints = parse_model_endpoints("vlm", load_settings())
            if not endpoints:
                endpoints = [{
                    "model": config.VLM_MODEL_TYPE,
                    "api_key": config.VLM_API_KEY,
                    "api_url": config.VLM_API_URL,
                }]
            self.endpoints = [{
                "model": ep["model"],
                "api_key": ep["api_key"],
                "api_url": _normalize_chat_endpoint(ep["api_url"]),
            } for ep in endpoints]
            self.endpoint_index = 0
            # 兼容旧属性
            self.api_url = self.endpoints[0]["api_url"]
            self.api_key = self.endpoints[0]["api_key"]
            self.model_type = self.endpoints[0]["model"]
            logging.info("VLM 模型链（按顺序容错）: %s", [e["model"] for e in self.endpoints])

            self.session = None
            
            # 事件循环和信号量
            self._loop = None
            self._semaphore = None
            
            # 任务计数器
            self._task_counter = 0
            
            logging.info(f"VLM 处理器初始化成功，最大并发数: {max_concurrent}")
            logging.info(f"API URL: {self.api_url}")
            logging.info(f"Model: {self.model_type}")
        except Exception as e:
            logging.error(f"VLM 处理器初始化失败: {e}", exc_info=True)
            raise

    async def _get_session(self) -> aiohttp.ClientSession:
        """
        获取或创建 HTTP 会话
        
        Returns:
            aiohttp.ClientSession: HTTP 会话
        """
        if self.session is None or self.session.closed:
            connector = aiohttp.TCPConnector(
                limit=self.max_concurrent * 2,  
                limit_per_host=self.max_concurrent * 2,
                ttl_dns_cache=300
            )
            timeout = aiohttp.ClientTimeout(total=60) 
            self.session = aiohttp.ClientSession(
                connector=connector,
                timeout=timeout
            )
        return self.session

    def close_sync(self):
        """
        同步关闭会话
        """
        if self.session and not self.session.closed:
            try:
                # 直接关闭连接器，不依赖事件循环
                if hasattr(self.session, '_connector') and self.session._connector:
                    self.session._connector.close()
                logging.info("HTTP 会话已同步关闭")
            except Exception as e:
                logging.warning(f"同步关闭会话时出错: {e}")

    def _image_to_base64(self, image_path: str) -> str:
        """
        将图片转换为 base64 编码

        Args:
            image_path: 图片路径
            
        Returns:
            str: base64 编码的图片数据 URL
        """
        with Image.open(image_path) as img:
            # 转换为 RGB（如果是 RGBA）
            if img.mode in ('RGBA', 'LA', 'P'):
                img = img.convert('RGB')
            
            # 压缩图片（如果太大）
            max_size = (1024, 1024)
            if img.size[0] > max_size[0] or img.size[1] > max_size[1]:
                img.thumbnail(max_size, Image.Resampling.LANCZOS)
            
            # 转换为 base64
            buffer = io.BytesIO()
            img.save(buffer, format='JPEG', quality=85)
            img_bytes = buffer.getvalue()
            img_base64 = base64.b64encode(img_bytes).decode('utf-8')
            
            return f"data:image/jpeg;base64,{img_base64}"

    async def _call_api(
        self,
        image_path: str,
        prompt: str,
        task_id: int = 0
    ) -> dict:
        """
        调用 VLM API

        Args:
            image_path: 图片路径
            prompt: 提示词
            task_id: 任务ID
            
        Returns:
            dict: API 响应的 JSON 数据
        """
        session = await self._get_session()
        ep = self.endpoints[self.endpoint_index]

        # 将图片转换为 base64
        image_data_url = self._image_to_base64(image_path)
        
        # 构建请求体
        payload = {
            "model": ep["model"],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": image_data_url
                            }
                        },
                        {
                            "type": "text",
                            "text": prompt
                        }
                    ]
                }
            ],
            "temperature": self.temperature
        }
        
        # 构建请求头
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {ep['api_key']}"
        }
        
        # 发送请求
        logging.debug(f"[任务{task_id}] 发送 API 请求 (model={ep['model']})...")
        async with session.post(ep["api_url"], json=payload, headers=headers) as response:
            response.raise_for_status()
            result = await response.json()
            logging.debug(f"[任务{task_id}] API 响应成功")
            return result

    def _switch_endpoint(self) -> bool:
        """切到下一个 VLM 端点；成功切换返回 True，已是最后一个返回 False。"""
        if self.endpoint_index + 1 < len(self.endpoints):
            self.endpoint_index += 1
            ep = self.endpoints[self.endpoint_index]
            self.api_url, self.api_key, self.model_type = ep["api_url"], ep["api_key"], ep["model"]
            logging.warning("VLM 切换到下一个模型: %s", self.model_type)
            return True
        return False

    def _get_semaphore(self):
        """
        获取或创建信号量
        """
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.max_concurrent)
        return self._semaphore

    async def _score_frame_async(
        self,
        image_path: str,
        topic: str,
        task_id: int = 0,
        max_retries: int = 5
    ) -> Tuple[int, str]:
        """
        异步评估单张图片

        Args:
            image_path: 图片路径
            topic: 评估主题
            task_id: 任务ID
            max_retries: 最大重试次数

        Returns:
            tuple[int, str]: 返回一个元组，包含 (相关性得分, 图片描述)。
                             如果处理失败，则返回 (-1, "处理失败")。
        """
        semaphore = self._get_semaphore()
        async with semaphore:
            # 构建提示词（各模型共用）
            prompt = (
                f"你是一个图片理解专家，你需要根据我的要求回答图片相关的问题。\n"
                f"1. 你需要描述图片的内容，具体有什么。描述要完整清晰有条理。\n"
                f"2. 你需要判断图片的内容是否符合【{topic}】的主题。"
                f"满分10分，最低分0分。你需要认真判断主题和画面内容的关系并给出合理的评分。\n"
                f"3. 你需要结构化的回复，并且使用json结构。\n"
                f'回复样例：{{"图片内容": "描述图片中的内容即可", "相关性打分": 10}}'
            )
            per_model = max(1, max_retries // max(1, len(self.endpoints)))
            # 从当前索引开始遍历模型链：某模型重试耗尽则切下一个
            for _ in range(len(self.endpoints)):
                for attempt in range(1, per_model + 1):
                    try:
                        logging.info(
                            f"[任务{task_id}] 开始评估图片 '{image_path}' "
                            f"(模型 {self.model_type}, 尝试 {attempt}/{per_model})"
                        )
                        response = await self._call_api(image_path, prompt, task_id)
                        if 'choices' in response and len(response['choices']) > 0:
                            content = response['choices'][0]['message']['content']
                            if '```json' in content:
                                json_str = content.split('```json')[1].split('```')[0].strip()
                            elif '```' in content:
                                json_str = content.split('```')[1].split('```')[0].strip()
                            else:
                                json_str = content.strip()
                            result = json.loads(json_str)
                            score = int(result.get('相关性打分', 0))
                            description = result.get('图片内容', '')
                            logging.info(
                                f"[任务{task_id}] 图片 '{image_path}' 评估完成，得分: {score}")
                            return (score, description)
                        raise ValueError("API 返回空响应")
                    except Exception as e:
                        msg = str(e)
                        logging.warning(
                            f"[任务{task_id}] 评估图片 '{image_path}' 失败 "
                            f"(模型 {self.model_type}, 尝试 {attempt}/{per_model}): {msg}")
                        if attempt < per_model:
                            if "429" in msg or "throttl" in msg.lower() or "rate" in msg.lower():
                                await asyncio.sleep(min(30, 2 ** attempt) + random.uniform(0, 1))
                            else:
                                await asyncio.sleep(1)
                # 当前模型重试耗尽，切下一个
                if not self._switch_endpoint():
                    break
            logging.error(f"[任务{task_id}] 图片 '{image_path}' 全部模型均失败")
            return (-1, "处理失败")
    
    async def _score_frames_batch_async(
        self,
        image_paths: List[str],
        topics: Union[str, List[str]]
    ) -> List[Tuple[int, str]]:
        """
        批量异步评估图片
        
        Args:
            image_paths: 图片路径列表
            topics: 主题
            
        Returns:
            List[Tuple[int, str]]: 评估结果列表，每个元素为 (相关性得分, 图片描述)
        """
        # 如果 topics 是单个字符串，扩展为列表
        if isinstance(topics, str):
            topics_list = [topics] * len(image_paths)
        else:
            topics_list = topics
            
        if len(image_paths) != len(topics_list):
            raise ValueError("图片数量和主题数量不匹配")
        
        logging.info(f"开始批量异步评估 {len(image_paths)} 张图片...")
        
        # 创建所有任务
        tasks = [
            self._score_frame_async(img, topic, task_id=i+1)
            for i, (img, topic) in enumerate(zip(image_paths, topics_list))
        ]
        
        # 并发执行所有任务
        results = await asyncio.gather(*tasks)
        
        # 统计成功率
        successful = sum(1 for score, _ in results if score > 0)
        logging.info(f"批量评估完成，成功: {successful}/{len(results)}")
        
        return results
    
    def score_frames_batch(
        self,
        image_paths: List[str],
        topic: str
    ) -> List[Tuple[int, str]]:
        """
        批量评估图片
        
        Args:
            image_paths: 图片路径列表
            topic: 评估主题（所有图片使用相同主题）
            
        Returns:
            List[Tuple[int, str]]: 评估结果列表，每个元素为 (相关性得分, 图片描述)
        """
        # 获取或创建事件循环
        loop = self._get_or_create_loop()
        
        # 在事件循环中运行批量异步评估
        results = loop.run_until_complete(
            self._score_frames_batch_async(image_paths, topic)
        )
        
        return results
    
    def _get_or_create_loop(self):
        """
        获取或创建事件循环
        """
        if self._loop is None or self._loop.is_closed():
            try:
                # 尝试获取当前事件循环
                self._loop = asyncio.get_event_loop()
                if self._loop.is_closed():
                    raise RuntimeError("Event loop is closed")
            except RuntimeError:
                # 如果没有事件循环或已关闭，创建新的
                self._loop = asyncio.new_event_loop()
                asyncio.set_event_loop(self._loop)
        return self._loop
    
    def score_frame(self, image_path: str, topic: str) -> Tuple[int, str]:
        """
        同步接口
        
        Args:
            image_path: 图片路径
            topic: 评估主题
            
        Returns:
            tuple[int, str]: 返回一个元组，包含 (相关性得分, 图片描述)。
                             如果处理失败，则返回 (-1, "处理失败")。
        """
        # 获取持久化的事件循环
        loop = self._get_or_create_loop()
        
        # 增加任务计数器
        self._task_counter += 1
        task_id = self._task_counter
        
        result = loop.run_until_complete(
            self._score_frame_async(image_path, topic, task_id=task_id)
        )
        return result
    
    async def close(self):
        """
        关闭 HTTP 会话
        """
        if self.session and not self.session.closed:
            await self.session.close()
            logging.info("HTTP 会话已关闭")
    
    def __del__(self):
        """
        析构函数，确保资源释放
        """
        try:
            self.close_sync()
            
            # 关闭事件循环
            if self._loop and not self._loop.is_closed():
                self._loop.close()
        except Exception:
            pass
