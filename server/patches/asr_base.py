import os
import io
import wave
import uuid
import json
import time
import queue
import shutil
import asyncio
import tempfile
import traceback
import threading

from abc import ABC, abstractmethod
from config.logger import setup_logging
from core.providers.asr.dto.dto import InterfaceType
from core.handle.receiveAudioHandle import startToChat
from core.handle.reportHandle import enqueue_asr_report
from core.utils.util import remove_punctuation_and_length
from core.handle.receiveAudioHandle import handleAudioMessage
from typing import Optional, Tuple, List, NamedTuple, TYPE_CHECKING


if TYPE_CHECKING:
    from core.connection import ConnectionHandler

TAG = __name__
logger = setup_logging()

# --- HarmoChrono loc on truoc ASR (anh Khoa lenh cai 31/12/2026) ---
# Model base_16k native 16 kHz cho ASR (khong can resample 48k), chay
# ONNX CPU, khong PyTorch. Cong tac: file data/harmochrono_enabled
# chua "0" la tat, "1"/khong co file la bat; env HARMOCHRONO=off tat.
# Loi/timeout -> bypass dung audio goc, khong chet phien nghe.
_HC_LOCK = threading.Lock()
_HC_ISO = None
_HC_FAILED = False

def _hc_enabled():
    if os.environ.get("HARMOCHRONO", "").lower() in ("off", "0", "false"):
        return False
    try:
        with open("data/harmochrono_enabled") as f:
            return f.read().strip() not in ("0", "off", "false")
    except Exception:
        return True

def _hc_denoise_pcm16(pcm_bytes, reset=True):
    """PCM16 mono 16 kHz -> PCM16 da loc; nem exception de caller bypass."""
    global _HC_ISO, _HC_FAILED
    import sys
    # Nhuong CPU cho TTS/websocket: thread loc on chay nice +5.
    if not getattr(_hc_denoise_pcm16, "_niced", None):
        _hc_denoise_pcm16._niced = set()
    _tid = threading.get_ident()
    if _tid not in _hc_denoise_pcm16._niced:
        _hc_denoise_pcm16._niced.add(_tid)
        try:
            os.nice(5)
        except Exception:
            pass
    if "data/harmochrono_pkg" not in sys.path:
        sys.path.append("data/harmochrono_pkg")
    import numpy as np
    with _HC_LOCK:
        if _HC_ISO is None:
            if _HC_FAILED:
                raise RuntimeError("harmochrono load failed before")
            try:
                os.environ.setdefault(
                    "HF_HOME", "/opt/xiaozhi-esp32-server/data/hf_cache")
                from harmochrono import VoiceIsolator
                _HC_ISO = VoiceIsolator.from_pretrained(
                    preset=os.environ.get("HARMOCHRONO_MODEL", "base_16k"),
                    threads=1, cache_dir="data/hf_cache")
                logger.bind(tag=TAG).info("HarmoChrono loaded base_16k threads=1")
            except Exception:
                _HC_FAILED = True
                raise
        y = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if reset:
            _HC_ISO.reset()
        out = np.asarray(
            _HC_ISO.process_array(y.copy(), sample_rate=16000),
            dtype=np.float32).reshape(-1)
    if len(out) == 0:
        raise RuntimeError("harmochrono empty output")
    # Bu muc am ve RMS goc (tran 2x) de ASR khong bi tieng qua nho.
    rms_in = float(np.sqrt(np.mean(y.astype(np.float64) ** 2)) + 1e-12)
    rms_out = float(np.sqrt(np.mean(out.astype(np.float64) ** 2)) + 1e-12)
    gain = min(rms_in / rms_out, 2.0)
    out = np.clip(out * gain, -1.0, 1.0)
    return (out * 32767).astype(np.int16).tobytes()



# --- Toi uu do tre 31/12/2026: gate SNR + trim + streaming chunk 1s ---
from concurrent.futures import ThreadPoolExecutor as _HC_TPE
_HC_EXEC = _HC_TPE(max_workers=1, thread_name_prefix="harmochrono")
_HC_CHUNK = 32000  # 1.0s PCM16 16kHz

def _hc_stats(pcm_bytes):
    """(noise_floor_db, speech_db) tu frame 20ms."""
    import numpy as np
    y = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float64) / 32768.0
    n = len(y) // 320
    if n < 5:
        return -70.0, -70.0
    fr = y[:n * 320].reshape(n, 320)
    db = 20 * np.log10(np.sqrt(np.mean(fr ** 2, axis=1)) + 1e-12)
    return float(np.percentile(db, 10)), float(np.percentile(db, 90))

def _hc_should_denoise(pcm_bytes):
    floor_db, speech_db = _hc_stats(pcm_bytes)
    # Phong yen: san on thap -> bo qua loc, tiet kiem ~0.8x thoi luong cau.
    # Trong xe san on ~-24dB -> loc. SNR rat cao cung bo qua.
    return not (floor_db < -42.0 or (speech_db - floor_db) > 24.0), floor_db, speech_db

def _hc_trim(pcm_bytes):
    """Cat im lang dau/duoi (giu pad 240ms) truoc khi loc."""
    import numpy as np
    y = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float64) / 32768.0
    n = len(y) // 320
    if n < 10:
        return pcm_bytes
    fr = y[:n * 320].reshape(n, 320)
    db = 20 * np.log10(np.sqrt(np.mean(fr ** 2, axis=1)) + 1e-12)
    floor_db = float(np.percentile(db, 10))
    thr = max(floor_db + 10.0, -48.0)
    idx = np.where(db > thr)[0]
    if len(idx) == 0:
        return pcm_bytes
    a = max(0, idx[0] - 12) * 320 * 2
    b = min(n, idx[-1] + 13) * 320 * 2
    return pcm_bytes[a:b] if b - a >= 32000 else pcm_bytes

class ASRProviderBase(ABC):
    def __init__(self):
        pass

    # 打开音频通道
    async def open_audio_channels(self, conn: "ConnectionHandler"):
        conn.asr_priority_thread = threading.Thread(
            target=self.asr_text_priority_thread, args=(conn,), daemon=True
        )
        conn.asr_priority_thread.start()

    # 有序处理ASR音频
    def asr_text_priority_thread(self, conn: "ConnectionHandler"):
        while not conn.stop_event.is_set():
            try:
                message = conn.asr_audio_queue.get(timeout=1)
                future = asyncio.run_coroutine_threadsafe(
                    handleAudioMessage(conn, message),
                    conn.loop,
                )
                future.result()
            except queue.Empty:
                continue
            except Exception as e:
                logger.bind(tag=TAG).error(
                    f"处理ASR文本失败: {str(e)}, 类型: {type(e).__name__}, 堆栈: {traceback.format_exc()}"
                )
                continue

    # 接收音频
    async def receive_audio(self, conn: "ConnectionHandler", pcm_frame, audio_have_voice):
        if conn.client_listen_mode == "manual":
            # 手动模式：缓存音频用于ASR识别
            conn.asr_audio.append(pcm_frame)
        else:
            # 自动/实时模式：使用VAD检测
            conn.asr_audio.append(pcm_frame)

            # 如果没有语音，且之前也没有声音，缓存部分音频
            if not audio_have_voice and not conn.client_have_voice:
                conn.asr_audio = conn.asr_audio[-10:]
                return

            # HarmoChrono streaming: loc chunk 1s ngay trong luc nghe,
            # dut cau chi con duoi <1s phai cho. Loi -> fallback loc toan cau.
            try:
                if _hc_enabled() and audio_have_voice:
                    st = getattr(conn, "_hc_st", None)
                    if st is None or len(conn.asr_audio) <= 11:
                        st = {"buf": bytearray(b"".join(conn.asr_audio)),
                              "futs": [], "decided": None, "first": True}
                        conn._hc_st = st
                    else:
                        st["buf"] += pcm_frame
                    while len(st["buf"]) >= _HC_CHUNK:
                        chunk = bytes(st["buf"][:_HC_CHUNK])
                        del st["buf"][:_HC_CHUNK]
                        if st["decided"] is None:
                            st["decided"], _fl, _sp = _hc_should_denoise(chunk)
                            logger.bind(tag=TAG).info(
                                f"HarmoChrono gate floor={_fl:.0f}dB "
                                f"speech={_sp:.0f}dB denoise={st['decided']}")
                        if not st["decided"]:
                            st["buf"] = bytearray()
                            break
                        loop = asyncio.get_running_loop()
                        st["futs"].append(loop.run_in_executor(
                            _HC_EXEC, _hc_denoise_pcm16, chunk, st["first"]))
                        st["first"] = False
            except Exception as _e:
                logger.bind(tag=TAG).warning(f"HarmoChrono stream setup fail: {_e}")
                conn._hc_st = None

            # 自动模式下通过VAD检测到语音停止时触发识别
            if conn.asr.interface_type != InterfaceType.STREAM and conn.client_voice_stop:
                # 直接使用asr_audio中的PCM数据
                pcm_bytes = b"".join(conn.asr_audio)
                # 检查是否有足够的音频数据（每帧1920字节，15帧约28800字节）
                if len(pcm_bytes) > 1920 * 15:
                    _st = getattr(conn, "_hc_st", None)
                    conn._hc_st = None
                    conn._hc_pre_cleaned = False
                    if _st and _st["futs"]:
                        try:
                            _t0 = time.monotonic()
                            if len(_st["buf"]) > 0:
                                loop = asyncio.get_running_loop()
                                _st["futs"].append(loop.run_in_executor(
                                    _HC_EXEC, _hc_denoise_pcm16,
                                    bytes(_st["buf"]), _st["first"]))
                            _parts = await asyncio.wait_for(
                                asyncio.gather(*_st["futs"]),
                                timeout=len(pcm_bytes) / 32000.0 * 1.5 + 3.0)
                            _clean = b"".join(_parts)
                            if _clean:
                                logger.bind(tag=TAG).info(
                                    f"HarmoChrono stream ok chunks={len(_parts)} "
                                    f"dur={len(pcm_bytes)/32000.0:.2f}s "
                                    f"tail_wait={time.monotonic()-_t0:.2f}s")
                                pcm_bytes = _clean
                                conn._hc_pre_cleaned = True
                        except Exception as _e:
                            logger.bind(tag=TAG).warning(
                                f"HarmoChrono stream bypass (audio goc): {_e}")
                    await self.handle_voice_stop(conn, [pcm_bytes])
                conn.reset_audio_states()

    # 处理语音停止
    async def handle_voice_stop(self, conn: "ConnectionHandler", asr_audio_task: List[bytes]):
        """并行处理ASR和声纹识别"""
        try:
            total_start_time = time.monotonic()

            # 数据已经是PCM直接使用
            pcm_data = asr_audio_task
            combined_pcm_data = b"".join(pcm_data)

            # 预先准备WAV数据
            wav_data = None
            if conn.voiceprint_provider and combined_pcm_data:
                wav_data = self._pcm_to_wav(combined_pcm_data)

            # 定义ASR任务
            asr_task = self.speech_to_text_wrapper(
                asr_audio_task, conn.session_id,
                skip_denoise=getattr(conn, "_hc_pre_cleaned", False)
            )
            conn._hc_pre_cleaned = False

            if conn.voiceprint_provider and wav_data:
                voiceprint_task = conn.voiceprint_provider.identify_speaker(
                    wav_data, conn.session_id
                )
                # 并发等待两个结果
                asr_result, voiceprint_result = await asyncio.gather(
                    asr_task, voiceprint_task, return_exceptions=True
                )
            else:
                asr_result = await asr_task
                voiceprint_result = None

            # 记录识别结果 - 检查是否为异常
            if isinstance(asr_result, Exception):
                logger.bind(tag=TAG).error(f"ASR识别失败: {asr_result}")
                raw_text = ""
            else:
                raw_text, _ = asr_result

            if isinstance(voiceprint_result, Exception):
                logger.bind(tag=TAG).error(f"声纹识别失败: {voiceprint_result}")
                speaker_name = ""
            else:
                speaker_name = voiceprint_result

            # 判断 ASR 结果类型
            if isinstance(raw_text, dict):
                # FunASR 返回的 dict 格式
                if speaker_name:
                    raw_text["speaker"] = speaker_name

                # 记录识别结果
                if raw_text.get("language"):
                    logger.bind(tag=TAG).info(f"识别语言: {raw_text['language']}")
                if raw_text.get("emotion"):
                    logger.bind(tag=TAG).info(f"识别情绪: {raw_text['emotion']}")
                if raw_text.get("content"):
                    logger.bind(tag=TAG).info(f"识别文本: {raw_text['content']}")
                if speaker_name:
                    logger.bind(tag=TAG).info(f"识别说话人: {speaker_name}")

                # 转换为 JSON 字符串用于下游
                enhanced_text = json.dumps(raw_text, ensure_ascii=False)
                content_for_length_check = raw_text.get("content", "")
            else:
                # 其他 ASR 返回的纯文本
                if raw_text:
                    logger.bind(tag=TAG).info(f"识别文本: {raw_text}")
                if speaker_name:
                    logger.bind(tag=TAG).info(f"识别说话人: {speaker_name}")

                # 构建包含说话人信息的JSON字符串
                enhanced_text = self._build_enhanced_text(raw_text, speaker_name)
                content_for_length_check = raw_text

            # 性能监控
            total_time = time.monotonic() - total_start_time
            logger.bind(tag=TAG).debug(f"总处理耗时: {total_time:.3f}s")

            # 检查文本长度
            text_len, _ = remove_punctuation_and_length(content_for_length_check)
            self.stop_ws_connection()

            if text_len > 0:
                audio_snapshot = asr_audio_task.copy()
                enqueue_asr_report(conn, enhanced_text, audio_snapshot)
                # 使用自定义模块进行上报
                await startToChat(conn, enhanced_text)
        except Exception as e:
            logger.bind(tag=TAG).error(f"处理语音停止失败: {e}")
            import traceback

            logger.bind(tag=TAG).debug(f"异常详情: {traceback.format_exc()}")

    def _build_enhanced_text(self, text: str, speaker_name: Optional[str]) -> str:
        """构建包含说话人信息的文本（仅用于纯文本ASR）"""
        if speaker_name and speaker_name.strip():
            return json.dumps(
                {"speaker": speaker_name, "content": text}, ensure_ascii=False
            )
        else:
            return text

    def _pcm_to_wav(self, pcm_data: bytes) -> bytes:
        """将PCM数据转换为WAV格式"""
        if len(pcm_data) == 0:
            logger.bind(tag=TAG).warning("PCM数据为空，无法转换WAV")
            return b""

        # 确保数据长度是偶数（16位音频）
        if len(pcm_data) % 2 != 0:
            pcm_data = pcm_data[:-1]

        # 创建WAV文件头
        wav_buffer = io.BytesIO()
        try:
            with wave.open(wav_buffer, "wb") as wav_file:
                wav_file.setnchannels(1)  # 单声道
                wav_file.setsampwidth(2)  # 16位
                wav_file.setframerate(16000)  # 16kHz采样率
                wav_file.writeframes(pcm_data)

            wav_buffer.seek(0)
            wav_data = wav_buffer.read()

            return wav_data
        except Exception as e:
            logger.bind(tag=TAG).error(f"WAV转换失败: {e}")
            return b""

    def stop_ws_connection(self):
        pass

    async def close(self):
        pass

    class AudioArtifacts(NamedTuple):
        pcm_frames: List[bytes]
        """PCM音频帧列表"""
        pcm_bytes: bytes
        """合并后的PCM音频字节数据"""
        file_path: Optional[str]
        """WAV文件路径"""
        temp_path: Optional[str]
        """临时WAV文件路径"""

    def get_current_artifacts(self) -> Optional["ASRProviderBase.AudioArtifacts"]:
        return self._current_artifacts

    def requires_file(self) -> bool:
        """是否需要文件输入"""
        return False

    def prefers_temp_file(self) -> bool:
        """是否优先使用临时文件"""
        return False

    def build_temp_file(self, pcm_bytes: bytes) -> Optional[str]:
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as temp_file:
                temp_path = temp_file.name
            with wave.open(temp_path, "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(16000)
                wav_file.writeframes(pcm_bytes)
            return temp_path
        except Exception as e:
            logger.bind(tag=TAG).error(f"临时音频文件生成失败: {e}")
            return None

    def save_audio_to_file(self, pcm_data: List[bytes], session_id: str) -> str:
        """PCM数据保存为WAV文件"""
        module_name = __name__.split(".")[-1]
        file_name = f"asr_{module_name}_{session_id}_{uuid.uuid4()}.wav"
        file_path = os.path.join(self.output_dir, file_name)

        with wave.open(file_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)  # 2 bytes = 16-bit
            wf.setframerate(16000)
            wf.writeframes(b"".join(pcm_data))

        return file_path

    async def speech_to_text_wrapper(
        self, pcm_data: List[bytes], session_id: str,
        skip_denoise: bool = False
    ) -> Tuple[Optional[str], Optional[str]]:
        file_path = None
        temp_path = None
        try:
            combined_pcm_data = b"".join(pcm_data)

            # HarmoChrono loc on truoc ASR; loi/timeout bypass audio goc.
            # Gate SNR: sach thi bo qua; trim im lang truoc khi loc.
            if combined_pcm_data and _hc_enabled() and not skip_denoise:
                _t0 = time.monotonic()
                _do, _fl, _sp = _hc_should_denoise(combined_pcm_data)
                if not _do:
                    logger.bind(tag=TAG).info(
                        f"HarmoChrono skip clean floor={_fl:.0f}dB "
                        f"speech={_sp:.0f}dB")
                _trimmed = _hc_trim(combined_pcm_data) if _do else combined_pcm_data
                _dur = len(_trimmed) / 32000.0
                try:
                    _clean = await asyncio.wait_for(
                        asyncio.to_thread(_hc_denoise_pcm16, _trimmed),
                        timeout=_dur * 1.5 + 3.0) if _do else None
                    if _clean:
                        combined_pcm_data = _clean
                        pcm_data = [_clean]
                    if _do:
                        logger.bind(tag=TAG).info(
                            f"HarmoChrono denoise ok dur={_dur:.2f}s "
                            f"took={time.monotonic()-_t0:.2f}s")
                except Exception as _e:
                    logger.bind(tag=TAG).warning(
                        f"HarmoChrono bypass (audio goc): {_e}")

            free_space = shutil.disk_usage(self.output_dir).free
            if free_space < len(combined_pcm_data) * 2:
                raise OSError("磁盘空间不足")

            if self.requires_file() and self.prefers_temp_file():
                temp_path = self.build_temp_file(combined_pcm_data)

            if (hasattr(self, "delete_audio_file") and not self.delete_audio_file) or (
                self.requires_file() and not self.prefers_temp_file()
            ):
                file_path = self.save_audio_to_file(pcm_data, session_id)

            if len(combined_pcm_data) == 0:
                artifacts = None
            else:
                artifacts = ASRProviderBase.AudioArtifacts(
                    pcm_frames=pcm_data,
                    pcm_bytes=combined_pcm_data,
                    file_path=file_path,
                    temp_path=temp_path,
                )

            text, _ = await self.speech_to_text(
                pcm_data, session_id, artifacts
            )
            return text, file_path
        except OSError as e:
            logger.bind(tag=TAG).error(f"文件操作错误: {e}")
            return None, None
        except Exception as e:
            logger.bind(tag=TAG).error(f"语音识别失败: {e}")
            return None, None
        finally:
            try:
                if temp_path and os.path.exists(temp_path):
                    os.unlink(temp_path)
                if (
                    hasattr(self, "delete_audio_file")
                    and self.delete_audio_file
                    and file_path
                    and os.path.exists(file_path)
                ):
                    os.remove(file_path)
            except Exception as e:
                logger.bind(tag=TAG).error(f"文件清理失败: {e}")

    @abstractmethod
    async def speech_to_text(
        self,
        opus_data: List[bytes],
        session_id: str,
        artifacts: Optional[AudioArtifacts] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """将语音数据转换为文本

        :param opus_data: 输入的Opus音频数据
        :param session_id: 会话ID
        :param artifacts: 音频工件，包含PCM数据、文件路径等
        :return: 识别结果文本和文件路径（如果有）
        """
        pass
