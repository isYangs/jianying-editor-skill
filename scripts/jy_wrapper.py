"""
JianYing Editor Skill - High Level Wrapper (Mixin Based)
旨在解决路径依赖、API 复杂度及严格校验问题。
"""

import argparse
import json
import os
import sys
import uuid
from typing import Optional, Union

# 环境初始化
from utils.env_setup import setup_env
setup_env()

# 导入工具函数
from utils.cli_protocol import emit_result, make_result
from utils.constants import SYNONYMS
from utils.formatters import (
    resolve_enum_with_synonyms, format_srt_time, safe_tim,
    get_duration_ffprobe_cached, get_default_drafts_root, get_all_drafts
)

# 导入基类与 Mixins
from core.project_base import JyProjectBase
from core.media_ops import MediaOpsMixin
from core.text_ops import TextOpsMixin
from core.vfx_ops import VfxOpsMixin
from core.mocking_ops import MockingOpsMixin

# macOS 支持模块
from core.macos_ops import (
    IS_MACOS, IS_WINDOWS,
    MacOSScreenRecorder, MacOSExportGuide,
    get_jianying_drafts_root_macos, get_platform_controller
)

try:
    import pyJianYingDraft as draft
    from pyJianYingDraft import VideoSceneEffectType, TransitionType
except ImportError:
    draft = None

# 平台特定的草稿根目录
def _get_drafts_root_with_macos_fallback():
    """获取草稿根目录，macOS 上自动使用正确的路径"""
    if IS_MACOS:
        macos_root = get_jianying_drafts_root_macos()
        if macos_root:
            return macos_root
        # 如果没找到，返回一个合理的默认值
        return os.path.expanduser("~/Library/Application Support/JianyingPro/User Data/Projects/com.lveditor.draft")
    return get_default_drafts_root()

class JyProject(JyProjectBase, MediaOpsMixin, TextOpsMixin, VfxOpsMixin, MockingOpsMixin):
    """
    高层封装工程类。通过多重继承 Mixins 实现功能解耦。
    """
    def __init__(self, *args, **kwargs):
        # macOS 上自动使用正确的草稿目录
        if IS_MACOS and 'drafts_root' not in kwargs:
            kwargs['drafts_root'] = _get_drafts_root_with_macos_fallback()
        super().__init__(*args, **kwargs)

    def _resolve_enum(self, enum_cls, name: str):
        return resolve_enum_with_synonyms(enum_cls, name, SYNONYMS)

    def add_clip(self, media_path: str, source_start: Union[str, int], duration: Union[str, int],
                 target_start: Union[str, int] = None, track_name: str = "VideoTrack", **kwargs):
        """高层剪辑接口：从媒体指定位置裁剪指定长度，并放入轨道。"""
        if target_start is None:
            target_start = self.get_track_duration(track_name)
        return self.add_media_safe(media_path, target_start, duration, track_name, source_start=source_start, **kwargs)

    def save(self):
        """保存并执行质检报告。"""
        self.script.save()
        self._patch_cloud_material_ids()
        self._force_activate_adjustments()

        draft_path = os.path.join(self.root, self.name)
        if os.path.exists(draft_path):
            os.utime(draft_path, None)

        # macOS 提示信息
        if IS_MACOS:
            print(f"✅ Project '{self.name}' saved (macOS mode).")
            print(f"📂 Draft location: {draft_path}")
            print("💡 Please open Jianying Pro to edit and export this draft.")
        else:
            print(f"✅ Project '{self.name}' saved and patched.")

        return {"status": "SUCCESS", "draft_path": draft_path, "platform": "macos" if IS_MACOS else "windows"}

    def export_video(self, output_path: str, resolution: str = "1080", fps: str = "30",
                   remote_host: str = None) -> dict:
        """
        导出视频。

        Args:
            output_path: 输出 MP4 路径
            resolution: 分辨率 (480/720/1080/2K/4K/8K)
            fps: 帧率 (24/25/30/50/60)
            remote_host: 远程 Windows Export Agent 地址 (如 "http://192.168.1.100:8765")
                       - 若设置，则使用远程 Agent 导出
                       - macOS 默认使用此方式（需配置 remote_host）
                       - 不设置则使用本地导出 (Windows)

        macOS 优先使用 remote_host 指定的 Windows Agent 进行导出。
        """
        if IS_MACOS or remote_host:
            # 使用远程 Windows Agent 导出
            guide = MacOSExportGuide()

            if remote_host:
                # 使用指定的远程 Agent
                try:
                    import requests
                    print(f"🔄 正在通过远程 Agent 导出: {remote_host}")

                    # 调用远程导出 API
                    response = requests.post(
                        f"{remote_host}/export",
                        json={
                            "draft_name": self.name,
                            "output_path": output_path,
                            "resolution": resolution,
                            "framerate": fps
                        },
                        timeout=30
                    )

                    if response.status_code == 200:
                        result = response.json()
                        task_id = result.get("task_id")
                        print(f"📋 任务已启动: {task_id}")
                        print(f"🔗 查询状态: {remote_host}/export/{task_id}/status")

                        # 轮询状态
                        import time
                        while True:
                            status_resp = requests.get(
                                f"{remote_host}/export/{task_id}/status",
                                timeout=10
                            )
                            status_data = status_resp.json()
                            status = status_data.get("status")

                            if status == "completed":
                                print(f"✅ 导出完成: {output_path}")
                                return {"status": "success", "output": output_path}
                            elif status == "failed":
                                print(f"❌ 导出失败: {status_data.get('error')}")
                                return {"status": "failed", "error": status_data.get("error")}
                            else:
                                progress = status_data.get("progress", 0)
                                print(f"⏳ 导出中... {progress}%")

                            time.sleep(5)

                    else:
                        raise Exception(f"API 返回错误: {response.status_code}")

                except ImportError:
                    return {"status": "error", "error": "requests 库未安装"}
                except Exception as e:
                    return {"status": "error", "error": str(e)}
            else:
                # 没有指定远程 Agent，显示手动引导
                instructions = guide.get_export_instructions(self.name)
                print("=" * 50)
                print("⚠️  macOS 无法直接自动导出")
                print("=" * 50)
                print(f"\n📂 草稿位置: {instructions['draft_path']}")
                print("\n📝 解决方案:")
                print("   1. 在 Windows 上运行 Export Agent 服务")
                print("   2. 设置 remote_host 参数:")
                print("      project.export_video('out.mp4', remote_host='http://Windows-IP:8765')")
                print()

                guide.open_in_finder(self.name)

                return {
                    "status": "remote_required",
                    "draft_path": instructions["draft_path"],
                    "hint": "需要配置 remote_host 指向 Windows Export Agent"
                }
        else:
            # Windows 本地导出
            try:
                from auto_exporter import auto_export

                code, summary = auto_export(
                    self.name,
                    output_path,
                    resolution=resolution,
                    framerate=fps,
                )
                if code == 0 and summary.get("ok"):
                    return {"status": "success", "output": output_path, "data": summary.get("data", {})}
                return {
                    "status": "failed",
                    "error": summary.get("reason", "export_failed"),
                    "code": summary.get("code", "export_failed"),
                }
            except Exception as e:
                return {"status": "error", "error": str(e)}

    @classmethod
    def from_template(
        cls,
        template_name: str,
        new_name: str,
        drafts_root: str = None,
        overwrite: bool = True,
    ) -> "JyProject":
        """安全克隆已有模板草稿并打开新项目，避免直接修改原模板。"""
        if draft is None:
            raise ImportError("pyJianYingDraft is not available.")
        root = os.path.abspath(drafts_root or _get_drafts_root_with_macos_fallback())
        df = draft.DraftFolder(root)
        # 复用命名清理逻辑，确保新草稿名安全
        temp_sanitizer = object.__new__(JyProjectBase)
        safe_new_name = temp_sanitizer._sanitize_project_name(new_name)
        script_file = df.duplicate_as_template(
            template_name,
            safe_new_name,
            allow_replace=overwrite,
        )
        return cls(
            safe_new_name,
            drafts_root=root,
            overwrite=overwrite,
            script_instance=script_file,
        )

    def export_srt(self, output_path: str = None) -> dict:
        """导出当前项目草稿中的文本轨道为 SRT 字幕文件。"""
        return export_draft_srt(
            self.name,
            output_path=output_path,
            drafts_root=self.root,
        )

    @staticmethod
    def get_screen_recorder(output_dir: str = None):
        """获取适合当前平台的屏幕录制器"""
        if IS_MACOS:
            return MacOSScreenRecorder(output_dir=output_dir)
        elif IS_WINDOWS:
            from tools.recording.recorder import ProGuiRecorder
            return ProGuiRecorder(output_dir=output_dir)
        else:
            raise NotImplementedError(f"不支持的平台: {sys.platform}")

    @staticmethod
    def is_macos() -> bool:
        """检查是否运行在 macOS"""
        return IS_MACOS

    @staticmethod
    def is_windows() -> bool:
        """检查是否运行在 Windows"""
        return IS_WINDOWS


def _extract_text_content(raw_content) -> str:
    """兼容剪映草稿中 JSON 字符串或纯文本格式的字幕内容。"""
    if isinstance(raw_content, dict):
        return str(raw_content.get("text", "")).strip()
    if not isinstance(raw_content, str):
        return ""
    stripped = raw_content.strip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict) and "text" in parsed:
                return str(parsed.get("text", "")).strip()
        except Exception:
            pass
    return stripped


def export_draft_srt(
    draft_name: str,
    output_path: str = None,
    drafts_root: str = None,
) -> dict:
    """从指定剪映草稿导出标准 SRT 字幕文件。"""
    root = os.path.abspath(drafts_root or _get_drafts_root_with_macos_fallback())
    draft_dir = os.path.join(root, draft_name)
    content_path = os.path.join(draft_dir, "draft_content.json")
    if not os.path.exists(content_path):
        raise FileNotFoundError(f"Draft content not found: {content_path}")

    with open(content_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    text_map = {}
    for item in data.get("materials", {}).get("texts", []):
        mat_id = item.get("id")
        if mat_id:
            text_map[mat_id] = _extract_text_content(item.get("content", ""))

    entries = []
    for track in data.get("tracks", []):
        if track.get("type") != "text":
            continue
        for seg in track.get("segments", []):
            tr = seg.get("target_timerange") or {}
            start_us = int(tr.get("start", 0))
            duration_us = int(tr.get("duration", 0))
            if duration_us <= 0:
                continue
            mat_id = seg.get("material_id", "")
            text_val = text_map.get(mat_id, "").strip()
            if not text_val:
                continue
            entries.append((start_us, start_us + duration_us, text_val))

    entries.sort(key=lambda item: (item[0], item[1]))

    target_path = os.path.abspath(output_path or os.path.join(draft_dir, f"{draft_name}.srt"))
    parent_dir = os.path.dirname(target_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    srt_blocks = []
    for idx, (start_us, end_us, text_val) in enumerate(entries, 1):
        srt_blocks.append(
            f"{idx}\n{format_srt_time(start_us)} --> {format_srt_time(end_us)}\n{text_val}\n"
        )

    with open(target_path, "w", encoding="utf-8") as f:
        f.write("\n".join(srt_blocks))

    return {
        "draft": draft_name,
        "output": target_path,
        "count": len(entries),
    }


# 导出工具函数以便向下兼容
__all__ = [
    "JyProject",
    "export_draft_srt",
    "get_default_drafts_root",
    "get_all_drafts",
    "safe_tim",
    "format_srt_time",
]


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="JianYing Editor Skill Wrapper CLI")
    subparsers = parser.add_subparsers(dest="command")

    clone_parser = subparsers.add_parser("clone", help="Clone an existing template draft safely")
    clone_parser.add_argument("--template", required=True, help="Source template draft name")
    clone_parser.add_argument("--name", required=True, help="New target draft name")
    clone_parser.add_argument("--drafts-root", default=None, help="Optional JianYing drafts root")
    clone_parser.add_argument(
        "--no-overwrite",
        action="store_true",
        help="Fail if target draft already exists",
    )
    clone_parser.add_argument("--json", action="store_true", help="Output JSON summary")

    srt_parser = subparsers.add_parser("export-srt", help="Export draft text tracks to an SRT file")
    srt_parser.add_argument("--name", required=True, help="Draft name")
    srt_parser.add_argument("--output", default=None, help="Output .srt file path")
    srt_parser.add_argument("--drafts-root", default=None, help="Optional JianYing drafts root")
    srt_parser.add_argument("--json", action="store_true", help="Output JSON summary")

    zoom_parser = subparsers.add_parser("apply-zoom", help="Apply smart zoom keyframes from recording events")
    zoom_parser.add_argument("--name", required=True, help="Project draft name")
    zoom_parser.add_argument("--video", required=True, help="Recorded video file path")
    zoom_parser.add_argument("--json", dest="events_json", required=True, help="Recorded events JSON path")
    zoom_parser.add_argument("--scale", type=float, default=150.0, help="Zoom scale percentage (default: 150)")
    zoom_parser.add_argument("--drafts-root", default=None, help="Optional JianYing drafts root")
    zoom_parser.add_argument(
        "--json-output",
        action="store_true",
        help="Output machine-readable JSON summary",
    )

    return parser


def main(argv=None) -> int:
    parser = _build_cli_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 0

    if args.command == "clone":
        try:
            project = JyProject.from_template(
                args.template,
                args.name,
                drafts_root=args.drafts_root,
                overwrite=not args.no_overwrite,
            )
            save_info = project.save()
            emit_result(
                make_result(
                    True,
                    "ok",
                    "",
                    {
                        "template": args.template,
                        "name": project.name,
                        "draft_path": save_info.get("draft_path", project.draft_dir),
                    },
                ),
                args.json,
            )
            return 0
        except (FileNotFoundError, FileExistsError, ValueError) as e:
            emit_result(
                make_result(False, "invalid_input", str(e), {"template": args.template, "name": args.name}),
                args.json,
            )
            return 2
        except Exception as e:
            emit_result(
                make_result(False, "clone_failed", str(e), {"template": args.template, "name": args.name}),
                args.json,
            )
            return 1

    if args.command == "export-srt":
        try:
            info = export_draft_srt(
                args.name,
                output_path=args.output,
                drafts_root=args.drafts_root,
            )
            emit_result(make_result(True, "ok", "", info), args.json)
            return 0
        except FileNotFoundError as e:
            emit_result(
                make_result(False, "draft_not_found", str(e), {"draft": args.name}),
                args.json,
            )
            return 2
        except Exception as e:
            emit_result(
                make_result(False, "export_srt_failed", str(e), {"draft": args.name}),
                args.json,
            )
            return 1

    if args.command == "apply-zoom":
        if not os.path.exists(args.video):
            emit_result(
                make_result(False, "video_not_found", f"Video not found: {args.video}", {"video": args.video}),
                args.json_output,
            )
            return 2
        if not os.path.exists(args.events_json):
            emit_result(
                make_result(
                    False,
                    "events_not_found",
                    f"Events JSON not found: {args.events_json}",
                    {"events_json": args.events_json},
                ),
                args.json_output,
            )
            return 2
        try:
            from smart_zoomer import apply_smart_zoom

            project = JyProject(args.name, drafts_root=args.drafts_root, overwrite=True)
            seg = project.add_media_safe(args.video, "0s")
            if seg is None:
                raise RuntimeError(f"Failed to import video into project: {args.video}")
            apply_smart_zoom(project, seg, args.events_json, zoom_scale=args.scale)
            save_info = project.save()
            emit_result(
                make_result(
                    True,
                    "ok",
                    "",
                    {
                        "name": project.name,
                        "video": os.path.abspath(args.video),
                        "events_json": os.path.abspath(args.events_json),
                        "scale": args.scale,
                        "draft_path": save_info.get("draft_path", project.draft_dir),
                    },
                ),
                args.json_output,
            )
            return 0
        except Exception as e:
            emit_result(
                make_result(
                    False,
                    "apply_zoom_failed",
                    str(e),
                    {"name": args.name, "video": args.video, "events_json": args.events_json},
                ),
                args.json_output,
            )
            return 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
