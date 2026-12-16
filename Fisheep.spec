# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [('index.html', '.'), ('app.ico', '.'), ('tray.ico', '.'), ('favicon.png', '.'), ('js', 'js'), ('css', 'css'), ('bridge/js', 'bridge/js'), ('assets', 'assets')]
binaries = []
# v1.0.660（审查修复 B19）：本项目包内模块由 buildlib.spec_refresh._autogen_hiddenimports() 构建时自动生成（第三方项保留手工清单）
hiddenimports = ['PIL', 'agent', 'agent.auto_continue', 'agent.auto_loop', 'agent.context', 'agent.interject', 'agent.loop', 'agent.loop_guard', 'agent.loop_ops', 'agent.messages', 'agent.session', 'agent.sse_parse', 'agent.sse_stream', 'agent.sys_prompts', 'agent.team', 'agent_tools', 'agent_tools.connectors', 'agent_tools.dispatch', 'agent_tools.dsh_bridge', 'agent_tools.executors', 'agent_tools.office_gen', 'agent_tools.os_ops', 'agent_tools.registry', 'agent_tools.skill_hub_data', 'agent_tools.skill_versions', 'agent_tools.skills', 'bridge', 'bridge.act', 'bridge.app_targets', 'bridge.cdp_client', 'bridge.download', 'bridge.frames', 'bridge.highlight', 'bridge.js_loader', 'bridge.os_windows', 'bridge.read', 'bridge.screenshot', 'bridge.targets', 'bridge.tucker', 'bridge.wecom_proc', 'bridge.win_send', 'bridge.windows', 'bs4', 'core', 'core.approval_dom', 'core.branding', 'core.cdp_capture', 'core.component_reminder', 'core.config', 'core.config_store', 'core.daemon', 'core.files', 'core.frontend_check', 'core.idle', 'core.instance_lock', 'core.logging', 'core.masking', 'core.migration_guide', 'core.notify', 'core.ocr', 'core.paths', 'core.portable', 'core.profile_bundle', 'core.relocate', 'core.result', 'core.run_replay_page', 'core.run_trace', 'core.safe_open', 'core.secrets', 'core.smoke', 'core.strings', 'core.target_profile', 'core.versioning', 'core.wecom_state', 'core.workspace_io', 'core_utils', 'ddgs', 'desktop', 'desktop._win32', 'desktop.attention', 'desktop.close_guard', 'desktop.daemons', 'desktop.quick_input', 'desktop.reply_popup', 'desktop.save_dialog_auto', 'desktop.shell', 'desktop.toast_tip', 'desktop.tray', 'desktop.ui_ops', 'desktop.webview_restore', 'docx', 'llm_client', 'olefile', 'openpyxl', 'pptx', 'pypdf', 'pypdfium2', 'pystray', 'pystray._base', 'pystray._win32', 'routes', 'routes.b_admin', 'routes.b_asr', 'routes.b_desktop', 'routes.b_macro', 'routes.b_memory', 'routes.b_models', 'routes.b_ocr_admin', 'routes.b_repair', 'routes.b_schedules', 'routes.chat', 'routes.conversations', 'routes.knowledge', 'routes.management', 'routes.personal', 'routes.security', 'routes.skills', 'routes.templates', 'routes.wecom', 'routes.workspace', 'services', 'services.approval_queue', 'services.asr', 'services.batch_flow', 'services.conversations', 'services.daily_digest', 'services.deliberation', 'services.doctor', 'services.event_notify', 'services.knowledge_ops', 'services.memory_ops', 'services.migration_pack', 'services.model_bench', 'services.retention', 'services.rule_check', 'services.scheduler', 'services.self_repair', 'services.skill_evolve', 'services.task_fingerprint', 'services.todo_watch', 'services.update_check', 'services.usage_stats', 'services.version_store', 'services.wecom_archive', 'striprtf', 'waitress', 'waitress.runner', 'websocket', 'websocket._logging', 'webview', 'webview.http', 'webview.js', 'webview.menu', 'webview.platforms', 'webview.platforms.edgechromium', 'webview.platforms.winforms', 'webview.util', 'webview.window', 'xlrd', 'yaml']
excludes = ['webview.platforms.cocoa', 'webview.platforms.gtk', 'webview.platforms.qt',
            # v1.0.535（QA 反馈：exe 40→98MB）：语音 ASR 依赖链改「设置页一键安装」旁挂
            # （pypi wheel 下载解压到 产物库/组件/asr/，services/asr.py 运行时动态加载）——
            # ctranslate2.dll 单文件 57MB，打进去不划算；onnxruntime 保留（OCR 用）。
            'faster_whisper', 'ctranslate2', 'tokenizers', 'huggingface_hub', 'av',
            'webview.platforms.qt5', 'webview.platforms.qt6', 'webview.platforms.cef',
            # 体积优化：源码零引用，排除 PyTorch 全家（约 360MB 未压缩）
            'torch', 'torchaudio', 'torchvision', 'triton', 'torchao',
            'torch.utils', 'torch.nn', 'torch.distributed', 'torch._C', 'torch._dynamo',
            # v1.0.306 启动优化：OCR 栈旁挂 产物库/ocr/（v1.0.738 起，见 hiddenimports 注释）。
            # numpy 仅被 OCR 路径使用（core_utils 的 OCR 函数），一并旁挂。
            'cv2', 'onnxruntime', 'rapidocr_onnxruntime', 'numpy', 'scipy',
            'shapely', 'pyclipper']
tmp_ret = collect_all('jsonschema')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
# v1.0.756（评审 P2-2）：迁移包口令加密用到 cryptography.fernet / PBKDF2HMAC，
# Rust 扩展必须随 frozen 包一起收，否则 exe 内加密导出会 fail-closed 不可用。
tmp_ret = collect_all('cryptography')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
# v1.0.306：rapidocr_onnxruntime / onnxruntime 的 collect_all 已移除（旁挂 产物库/ocr/）


a = Analysis(
    ['backend.py'],
    pathex=['.'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='Fisheep',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # v1.0.800（P2-23）：删死配置 upx=True——打包机上没有 UPX，PyInstaller 找不到
    # upx 就静默跳过，这行一直空转（upx_exclude 陪跑）。将来真要启用 UPX 压缩，
    # 把 upx=True 加回来并恢复 v1.0.470（P2-22）的排除清单：
    #   upx_exclude=["Python.Runtime.dll", "clr_loader/*", "pythonnet/*", "WebView2*", "e_sqlite3.dll"]
    # （.NET 互操作 / WebView2 是 UPX 经典炸点：启动崩溃与杀软误报，收益有限风险不对称）
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    # v1.0.800（P2-23）：保留「不签名」现状的注释锚——该参数只在 macOS 生效，
    # 当前 Windows 构建机恒为 None。将来是否启用代码签名（含 entitlements_file）
    # 是产品决策，构建链不单方面改（见 v1.0.800 报告「待决策项」）。
    codesign_identity=None,
    entitlements_file=None,
    icon=['app.ico'],
    version='version_info.txt',
)
