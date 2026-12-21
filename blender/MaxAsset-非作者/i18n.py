# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Localization for MaxAsset.

Detects the active Blender UI language (which follows the OS language when
Blender is set to Default / System) and registers translations for:

- Traditional Chinese (zh_HANT)
- Simplified Chinese (zh_HANS)
- Japanese (ja_JP)
- Spanish (es)
- French (fr_FR)
- Portuguese (pt_BR, pt_PT)

English remains the source language. RNA labels (bl_label, property names)
are translated automatically after registration. Runtime ``text=`` strings
must call :func:`_` (``pgettext_iface``). The GPU asset browser uses
``translate_ui`` and always follows Blender's current interface language.
"""

from __future__ import annotations

from typing import Mapping

import bpy

# Public helpers matching Blender's translation API.
try:
    from bpy.app.translations import (
        pgettext_iface as _,
        pgettext_tip as tip_,
        pgettext as pgettext,
    )
except ImportError:  # pragma: no cover - non-Blender unit tests
    def _(message: str, *args) -> str:  # type: ignore[misc]
        del args
        return message

    def tip_(message: str, *args) -> str:  # type: ignore[misc]
        del args
        return message

    def pgettext(message: str, *args) -> str:  # type: ignore[misc]
        del args
        return message


# Module key used with bpy.app.translations.register / unregister.
_TRANSLATION_MODULE = __name__

# Languages this add-on ships with (Blender locale codes).
SUPPORTED_LOCALES = (
    "zh_HANT",  # Traditional Chinese
    "zh_HANS",  # Simplified Chinese
    "ja_JP",
    "es",
    "fr_FR",
    "pt_BR",
    "pt_PT",
)

# Map common OS / BCP-47 tags onto Blender locale codes.
_LOCALE_ALIASES = {
    "zh": "zh_HANS",
    "zh_CN": "zh_HANS",
    "zh_SG": "zh_HANS",
    "zh_Hans": "zh_HANS",
    "zh_TW": "zh_HANT",
    "zh_HK": "zh_HANT",
    "zh_MO": "zh_HANT",
    "zh_Hant": "zh_HANT",
    "ja": "ja_JP",
    "jp": "ja_JP",
    "es_ES": "es",
    "es_MX": "es",
    "es_AR": "es",
    "fr": "fr_FR",
    "fr_CA": "fr_FR",
    "pt": "pt_BR",
    "pt_BR": "pt_BR",
    "pt_PT": "pt_PT",
}


def detect_language(context=None) -> str:
    """Return the active UI language code (e.g. ``zh_HANT``, ``en_US``).

    Preference order:
    1. Blender UI language preference (``DEFAULT`` resolves to the OS language)
    2. ``bpy.app.translations.locale``
    3. Python / OS locale
    4. ``en_US`` fallback
    """

    language = ""
    try:
        ctx = context if context is not None else bpy.context
        prefs = getattr(ctx, "preferences", None)
        view = getattr(prefs, "view", None) if prefs is not None else None
        language = str(getattr(view, "language", "") or "")
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        language = ""

    if not language or language in {"DEFAULT", "SYSTEM", "DEFAULT_SYSTEM"}:
        try:
            language = str(getattr(bpy.app.translations, "locale", "") or "")
        except (AttributeError, RuntimeError, TypeError):
            language = ""

    if not language or language in {"DEFAULT", "SYSTEM", "DEFAULT_SYSTEM"}:
        language = _system_locale()

    return normalize_locale(language) or "en_US"


def normalize_locale(language: str) -> str:
    """Normalize a language / locale tag to a Blender-style code."""

    raw = (language or "").strip().replace("-", "_").split(".", 1)[0].split("@", 1)[0]
    if not raw:
        return ""
    if raw in _LOCALE_ALIASES:
        return _LOCALE_ALIASES[raw]
    if raw in SUPPORTED_LOCALES:
        return raw

    # Match prefix (e.g. zh_TW_#Hant -> zh_TW).
    upper = raw
    for key in sorted(_LOCALE_ALIASES, key=len, reverse=True):
        mapped = _LOCALE_ALIASES[key]
        if (upper.casefold() == key.casefold() or
                upper.casefold().startswith(key.casefold() + "_")):
            return mapped
    if upper.startswith("zh_HANT") or upper.startswith("zh_Hant"):
        return "zh_HANT"
    if upper.startswith("zh_HANS") or upper.startswith("zh_Hans"):
        return "zh_HANS"
    if upper.startswith("zh_TW") or upper.startswith("zh_HK"):
        return "zh_HANT"
    if upper.startswith("zh"):
        return "zh_HANS"
    if upper.startswith("ja"):
        return "ja_JP"
    if upper.startswith("es"):
        return "es"
    if upper.startswith("fr"):
        return "fr_FR"
    if upper.startswith("pt_PT"):
        return "pt_PT"
    if upper.startswith("pt"):
        return "pt_BR"
    return raw


def _system_locale() -> str:
    import locale

    candidates = []
    try:
        candidates.append(locale.getlocale()[0])
    except (TypeError, ValueError):
        pass
    try:
        candidates.append(locale.getdefaultlocale()[0])  # type: ignore[deprecated-alias]
    except (TypeError, ValueError, AttributeError):
        pass
    try:
        import os

        for key in ("LANG", "LC_ALL", "LC_MESSAGES", "LANGUAGE"):
            value = os.environ.get(key)
            if value:
                candidates.append(value.split(".")[0].split(":")[0])
    except Exception:
        pass

    for candidate in candidates:
        if candidate:
            return str(candidate)
    return "en_US"


def is_supported_locale(language: str | None = None) -> bool:
    """True when *language* (or the detected UI language) has translations."""

    code = normalize_locale(language or detect_language())
    return code in SUPPORTED_LOCALES


def resolve_ui_language(context=None) -> str:
    """Resolve the current Blender interface language for MaxAsset UI."""
    context = context if context is not None else bpy.context
    try:
        if not context.preferences.view.use_translate_interface:
            return "en_US"
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    language = detect_language(context)
    code = normalize_locale(language)
    return code if code in SUPPORTED_LOCALES else "en_US"


def translate_ui(message: str, context=None) -> str:
    """Translate an authored UI label, never a filename or user-entered text.

    Formatting must happen after lookup. Reading the registered catalog
    directly also works for GPU text and in background tests while still
    respecting Blender's language and Translate Interface setting.
    """
    code = resolve_ui_language(context)
    return get_translations_dict().get(code, {}).get(("*", message), message)


# ---------------------------------------------------------------------------
# Translation catalog
# Format: msgid (English source) -> {locale: translated string}
# ---------------------------------------------------------------------------

# (English, zh_HANT, zh_HANS, ja_JP, es, fr_FR, pt)
_T = tuple[str, str, str, str, str, str, str]

_CATALOG: tuple[_T, ...] = (
    # --- Custom GPU browser ---
    ("Library", "資產庫", "资产库", "ライブラリ", "Biblioteca", "Bibliothèque", "Biblioteca"),
    ("Asset", "資產", "资产", "アセット", "Asset", "Asset", "Asset"),
    ("Preview Images", "預覽圖片", "预览图片", "プレビュー画像", "Imágenes de vista previa", "Images d’aperçu", "Imagens de prévia"),
    ("Search", "搜尋", "搜索", "検索", "Buscar", "Rechercher", "Buscar"),
    ("Close Max Browser", "關閉 Max 瀏覽器", "关闭 Max 浏览器", "Max ブラウザーを閉じる", "Cerrar navegador Max", "Fermer le navigateur Max", "Fechar navegador Max"),
    ("Back to Previous Editor", "返回上一個編輯器", "返回上一个编辑器", "前のエディターに戻る", "Volver al editor anterior", "Revenir à l’éditeur précédent", "Voltar ao editor anterior"),
    ("Catalog", "分類目錄", "分类目录", "カタログ", "Catálogo", "Catalogue", "Catálogo"),
    ("Catalog · Compact", "分類目錄 · 精簡", "分类目录 · 精简", "カタログ · コンパクト", "Catálogo · Compacto", "Catalogue · Compact", "Catálogo · Compacto"),
    ("All", "全部", "全部", "すべて", "Todos", "Tout", "Todos"),
    ("All Asset Paths", "所有資產路徑", "所有资产路径", "すべてのアセットパス", "Todas las rutas de assets", "Tous les chemins d’assets", "Todos os caminhos de assets"),
    ("More...", "更多…", "更多…", "さらに表示…", "Más…", "Plus…", "Mais…"),
    ("Loading asset index…", "正在載入資產索引…", "正在加载资产索引…", "アセットインデックスを読み込み中…", "Cargando índice de assets…", "Chargement de l’index des assets…", "Carregando índice de assets…"),
    ("No matching MAX assets", "沒有符合條件的 MAX 資產", "没有符合条件的 MAX 资产", "一致する MAX アセットがありません", "No hay assets MAX coincidentes", "Aucun asset MAX correspondant", "Nenhum asset MAX correspondente"),
    ("%d assets", "%d 個資產", "%d 个资产", "%d 個のアセット", "%d assets", "%d assets", "%d assets"),
    ("compact catalog", "精簡分類目錄", "精简分类目录", "コンパクトカタログ", "catálogo compacto", "catalogue compact", "catálogo compacto"),
    ("limit reached", "已達上限", "已达上限", "上限に到達", "límite alcanzado", "limite atteinte", "limite atingido"),
    ("%d inaccessible folders", "%d 個無法存取的資料夾", "%d 个无法访问的文件夹", "%d 個のフォルダーにアクセスできません", "%d carpetas inaccesibles", "%d dossiers inaccessibles", "%d pastas inacessíveis"),
    ("Open Max Asset to update", "開啟 Max Asset 以更新", "打开 Max Asset 以更新", "Max Asset を開いて更新", "Abra Max Asset para actualizar", "Ouvrez Max Asset pour actualiser", "Abra o Max Asset para atualizar"),
    ("No asset paths", "尚未設定資產路徑", "尚未设置资产路径", "アセットパスがありません", "No hay rutas de assets", "Aucun chemin d’assets", "Nenhum caminho de assets"),
    ("Scanning assets…", "正在掃描資產…", "正在扫描资产…", "アセットをスキャン中…", "Escaneando assets…", "Analyse des assets…", "Buscando assets…"),
    ("Asset scan failed: %s", "資產掃描失敗：%s", "资产扫描失败：%s", "アセットのスキャンに失敗：%s", "Falló el escaneo de assets: %s", "Échec de l’analyse des assets : %s", "Falha na busca de assets: %s"),
    ("Asset scan started in the background", "已在背景開始掃描資產", "已在后台开始扫描资产", "バックグラウンドでアセットのスキャンを開始しました", "Escaneo de assets iniciado en segundo plano", "Analyse des assets démarrée en arrière-plan", "Busca de assets iniciada em segundo plano"),
    ("Baking selected preview", "正在烘焙所選預覽", "正在烘焙所选预览", "選択したプレビューをベイク中", "Horneando vista previa seleccionada", "Calcul de l’aperçu sélectionné", "Gerando prévia selecionada"),
    ("Selected preview bake failed", "所選預覽烘焙失敗", "所选预览烘焙失败", "選択したプレビューのベイクに失敗", "Falló el horneado de la vista previa seleccionada", "Échec du calcul de l’aperçu sélectionné", "Falha ao gerar a prévia selecionada"),
    ("Baked selected preview", "已烘焙所選預覽", "已烘焙所选预览", "選択したプレビューをベイクしました", "Vista previa seleccionada horneada", "Aperçu sélectionné calculé", "Prévia selecionada gerada"),
    ("Baking previews %d/%d", "正在烘焙預覽 %d/%d", "正在烘焙预览 %d/%d", "プレビューをベイク中 %d/%d", "Horneando vistas previas %d/%d", "Calcul des aperçus %d/%d", "Gerando prévias %d/%d"),
    ("Baked %d previews", "已烘焙 %d 張預覽", "已烘焙 %d 张预览", "%d 枚のプレビューをベイクしました", "%d vistas previas horneadas", "%d aperçus calculés", "%d prévias geradas"),
    ("%d failed", "%d 項失敗", "%d 项失败", "%d 件失敗", "%d fallidos", "%d échecs", "%d falhas"),
    ("Deleted %d baked previews", "已刪除 %d 張烘焙預覽", "已删除 %d 张烘焙预览", "%d 枚のベイク済みプレビューを削除しました", "%d vistas previas horneadas eliminadas", "%d aperçus calculés supprimés", "%d prévias geradas excluídas"),
    ("Assign MAX Material", "指定 MAX 材質", "指定 MAX 材质", "MAX マテリアルを割り当て", "Asignar material MAX", "Assigner un matériau MAX", "Atribuir material MAX"),
    ("Load MAX Material", "載入 MAX 材質", "加载 MAX 材质", "MAX マテリアルを読み込み", "Cargar material MAX", "Charger un matériau MAX", "Carregar material MAX"),
    ("Bake/Rebake All Preview Images", "烘焙／重新烘焙所有預覽圖片", "烘焙／重新烘焙所有预览图片", "すべてのプレビュー画像をベイク／再ベイク", "Hornear/Rehornear todas las vistas previas", "Calculer/Recalculer tous les aperçus", "Gerar/Regenerar todas as prévias"),
    ("Bake/Rebake Preview Image", "烘焙／重新烘焙預覽圖片", "烘焙／重新烘焙预览图片", "プレビュー画像をベイク／再ベイク", "Hornear/Rehornear vista previa", "Calculer/Recalculer l’aperçu", "Gerar/Regenerar prévia"),
    ("Rebake Selected Preview Image", "重新烘焙所選預覽圖片", "重新烘焙所选预览图片", "選択したプレビュー画像を再ベイク", "Rehornear vista previa seleccionada", "Recalculer l’aperçu sélectionné", "Regenerar prévia selecionada"),
    ("Delete Baked Image", "刪除烘焙圖片", "删除烘焙图片", "ベイク済み画像を削除", "Eliminar imagen horneada", "Supprimer l’image calculée", "Excluir imagem gerada"),
    ("Delete All Baked Images", "刪除所有烘焙圖片", "删除所有烘焙图片", "すべてのベイク済み画像を削除", "Eliminar todas las imágenes horneadas", "Supprimer toutes les images calculées", "Excluir todas as imagens geradas"),
    ("Baking selected material preview", "正在烘焙所選材質預覽", "正在烘焙所选材质预览", "選択したマテリアルのプレビューをベイク中", "Horneando vista previa del material seleccionado", "Calcul de l’aperçu du matériau sélectionné", "Gerando prévia do material selecionado"),
    ("Confirm deletion to continue", "請確認刪除以繼續", "请确认删除以继续", "削除を確認して続行してください", "Confirme la eliminación para continuar", "Confirmez la suppression pour continuer", "Confirme a exclusão para continuar"),
    ("Could not start preview monitor", "無法啟動預覽進度監控", "无法启动预览进度监控", "プレビューの進捗監視を開始できませんでした", "No se pudo iniciar el seguimiento de las vistas previas", "Impossible de démarrer le suivi des aperçus", "Não foi possível iniciar o monitoramento das prévias"),
    ("Delete all MaxAsset-generated preview images?", "刪除所有由 MaxAsset 產生的預覽圖片？", "删除所有由 MaxAsset 生成的预览图片？", "MaxAsset が生成したプレビュー画像をすべて削除しますか？", "¿Eliminar todas las vistas previas generadas por MaxAsset?", "Supprimer tous les aperçus générés par MaxAsset ?", "Excluir todas as prévias geradas pelo MaxAsset?"),
    ("Original material and sidecar images are kept.", "原始材質與隨附圖片將會保留。", "原始材质与附带图片将会保留。", "元のマテリアルと付属画像は保持されます。", "Se conservan el material original y las imágenes adjuntas.", "Le matériau d’origine et les images associées sont conservés.", "O material original e as imagens associadas são mantidos."),
    ("I understand this deletes every baked preview", "我了解這會刪除所有烘焙預覽", "我了解这会删除所有烘焙预览", "すべてのベイク済みプレビューが削除されることを理解しました", "Entiendo que se eliminarán todas las vistas previas horneadas", "Je comprends que tous les aperçus calculés seront supprimés", "Entendo que todas as prévias geradas serão excluídas"),
    ("Deleted %d baked preview images", "已刪除 %d 張烘焙預覽圖片", "已删除 %d 张烘焙预览图片", "%d 枚のベイク済みプレビュー画像を削除しました", "%d imágenes de vista previa horneadas eliminadas", "%d images d’aperçu calculées supprimées", "%d imagens de prévia geradas excluídas"),
    ("Deleted selected baked preview", "已刪除所選烘焙預覽", "已删除所选烘焙预览", "選択したベイク済みプレビューを削除しました", "Vista previa horneada seleccionada eliminada", "Aperçu calculé sélectionné supprimé", "Prévia gerada selecionada excluída"),
    ("Material previews are already baking", "材質預覽已在烘焙中", "材质预览已在烘焙中", "マテリアルのプレビューはすでにベイク中です", "Las vistas previas de materiales ya se están horneando", "Le calcul des aperçus de matériaux est déjà en cours", "As prévias de materiais já estão sendo geradas"),
    ("No material previews were queued", "沒有材質預覽加入佇列", "没有材质预览加入队列", "待機中のマテリアルプレビューはありません", "No se pusieron vistas previas de materiales en cola", "Aucun aperçu de matériau mis en file", "Nenhuma prévia de material foi adicionada à fila"),
    ("Queued %d material previews", "已將 %d 個材質預覽加入佇列", "已将 %d 个材质预览加入队列", "%d 個のマテリアルプレビューを待機中", "%d vistas previas de materiales en cola", "%d aperçus de matériaux mis en file", "%d prévias de materiais adicionadas à fila"),
    ("The drop target cannot receive materials", "拖放目標無法接收材質", "拖放目标无法接收材质", "ドロップ先にマテリアルを割り当てられません", "El destino no puede recibir materiales", "La cible ne peut pas recevoir de matériaux", "O destino não pode receber materiais"),
    ("The dropped MAX material is unavailable", "拖放的 MAX 材質無法使用", "拖放的 MAX 材质不可用", "ドロップした MAX マテリアルは利用できません", "El material MAX soltado no está disponible", "Le matériau MAX déposé est indisponible", "O material MAX solto não está disponível"),
    ("This preview is already baking", "此預覽已在烘焙中", "此预览已在烘焙中", "このプレビューはすでにベイク中です", "Esta vista previa ya se está horneando", "Le calcul de cet aperçu est déjà en cours", "Esta prévia já está sendo gerada"),
    ("new slot", "新材質槽", "新材质槽", "新しいスロット", "nueva ranura", "nouvel emplacement", "novo espaço"),
    ("Drop %(asset)s on %(object)s (slot %(slot)d, replacing %(material)s)", "將 %(asset)s 拖放到 %(object)s（材質槽 %(slot)d，取代 %(material)s）", "将 %(asset)s 拖放到 %(object)s（材质槽 %(slot)d，替换 %(material)s）", "%(asset)s を %(object)s にドロップ（スロット %(slot)d、%(material)s を置換）", "Soltar %(asset)s en %(object)s (ranura %(slot)d, reemplazando %(material)s)", "Déposer %(asset)s sur %(object)s (emplacement %(slot)d, remplace %(material)s)", "Soltar %(asset)s em %(object)s (espaço %(slot)d, substituindo %(material)s)"),

    # --- Core / menu ---
    ("MaxAsset", "MaxAsset", "MaxAsset", "MaxAsset", "MaxAsset", "MaxAsset", "MaxAsset"),
    ("Max Asset", "Max Asset", "Max Asset", "Max Asset", "Max Asset", "Max Asset", "Max Asset"),
    ("3DsMax", "3DsMax", "3DsMax", "3DsMax", "3DsMax", "3DsMax", "3DsMax"),
    ("3DsMax (.max)", "3DsMax (.max)", "3DsMax (.max)", "3DsMax (.max)", "3DsMax (.max)", "3DsMax (.max)", "3DsMax (.max)"),
    ("Import 3DsMax (.max)", "匯入 3DsMax (.max)", "导入 3DsMax (.max)", "3DsMax (.max) をインポート", "Importar 3DsMax (.max)", "Importer 3DsMax (.max)", "Importar 3DsMax (.max)"),
    ("3DsMax Archive", "3DsMax 壓縮檔", "3DsMax 压缩包", "3DsMax アーカイブ", "Archivo 3DsMax", "Archive 3DsMax", "Arquivo 3DsMax"),
    ("3DsMax Archive (.zip/.7z/.rar)", "3DsMax 壓縮檔 (.zip/.7z/.rar)", "3DsMax 压缩包 (.zip/.7z/.rar)", "3DsMax アーカイブ (.zip/.7z/.rar)", "Archivo 3DsMax (.zip/.7z/.rar)", "Archive 3DsMax (.zip/.7z/.rar)", "Arquivo 3DsMax (.zip/.7z/.rar)"),
    ("Import 3DsMax Archive", "匯入 3DsMax 壓縮檔", "导入 3DsMax 压缩包", "3DsMax アーカイブをインポート", "Importar archivo 3DsMax", "Importer l’archive 3DsMax", "Importar arquivo 3DsMax"),
    ("Extract an archive and import its MAX file(s)", "解壓壓縮檔並匯入其中的 MAX 檔案", "解压压缩包并导入其中的 MAX 文件", "アーカイブを展開して MAX ファイルをインポート", "Extrae un archivo e importa sus archivos MAX", "Extrait une archive et importe ses fichiers MAX", "Extrai um arquivo e importa seus arquivos MAX"),

    # --- Common section labels ---
    ("Include", "包含", "包含", "含める", "Incluir", "Inclure", "Incluir"),
    ("Transform", "變換", "变换", "トランスフォーム", "Transformar", "Transformer", "Transformar"),
    ("Shader Nodes", "著色器節點", "着色器节点", "シェーダーノード", "Nodos de sombreado", "Nœuds de shader", "Nós de shader"),
    ("Setting", "設定", "设置", "設定", "Ajustes", "Réglages", "Configurações"),
    ("Import Settings", "匯入設定", "导入设置", "インポート設定", "Ajustes de importación", "Paramètres d’import", "Configurações de importação"),
    ("View", "檢視", "视图", "表示", "Vista", "Vue", "Visualização"),
    ("Select", "選取", "选择", "選択", "Seleccionar", "Sélectionner", "Selecionar"),
    ("Importer", "匯入器", "导入器", "インポーター", "Importador", "Importateur", "Importador"),
    ("Path", "路徑", "路径", "パス", "Ruta", "Chemin", "Caminho"),
    ("Preview", "預覽", "预览", "プレビュー", "Vista previa", "Aperçu", "Pré-visualização"),
    ("Save", "儲存", "保存", "保存", "Guardar", "Enregistrer", "Salvar"),
    ("Scale", "縮放", "缩放", "スケール", "Escala", "Échelle", "Escala"),
    ("Forward", "前方", "前方", "前方", "Adelante", "Avant", "Frente"),
    ("Up", "上方", "上方", "上方", "Arriba", "Haut", "Cima"),
    ("Enabled", "啟用", "启用", "有効", "Activado", "Activé", "Ativado"),
    ("Import", "匯入", "导入", "インポート", "Importar", "Importer", "Importar"),
    ("Imported", "已匯入", "已导入", "インポート済み", "Importado", "Importé", "Importado"),
    ("Import History", "匯入記錄", "导入记录", "インポート履歴", "Historial de importación", "Historique des importations", "Histórico de importação"),
    ("Repeated Material Import", "重複匯入材質", "重复导入材质", "同じマテリアルの再インポート", "Importación repetida de material", "Import répété du matériau", "Importação repetida de material"),
    ("Reuse Same Material", "使用相同材質", "使用相同材质", "同じマテリアルを再利用", "Reutilizar el mismo material", "Réutiliser le même matériau", "Reutilizar o mesmo material"),
    ("Create New Material", "新增材質", "新建材质", "新しいマテリアルを作成", "Crear material nuevo", "Créer un nouveau matériau", "Criar novo material"),

    # --- Import properties ---
    ("Auto Unit", "自動單位", "自动单位", "自動単位", "Unidad automática", "Unité auto", "Unidade automática"),
    ("Read the MAX system unit and convert dimensions to Blender meters", "讀取 MAX 系統單位並轉換為 Blender 公尺", "读取 MAX 系统单位并转换为 Blender 米", "MAX のシステム単位を読み取り Blender のメートルに変換", "Lee la unidad del sistema de MAX y convierte las dimensiones a metros de Blender", "Lit l’unité système MAX et convertit les dimensions en mètres Blender", "Lê a unidade do sistema MAX e converte as dimensões para metros do Blender"),
    ("Read the MAX system unit and convert to Blender meters", "讀取 MAX 系統單位並轉換為 Blender 公尺", "读取 MAX 系统单位并转换为 Blender 米", "MAX のシステム単位を読み取り Blender のメートルに変換", "Lee la unidad del sistema de MAX y convierte a metros de Blender", "Lit l’unité système MAX et convertit en mètres Blender", "Lê a unidade do sistema MAX e converte para metros do Blender"),
    ("Additional scale applied after automatic MAX unit conversion", "在自動 MAX 單位轉換後套用的額外縮放", "在自动 MAX 单位转换后应用的额外缩放", "MAX 単位の自動変換後に適用する追加スケール", "Escala adicional aplicada tras la conversión automática de unidades MAX", "Échelle supplémentaire appliquée après la conversion automatique des unités MAX", "Escala adicional aplicada após a conversão automática de unidades MAX"),
    ("Additional scale after automatic MAX unit conversion", "自動 MAX 單位轉換後的額外縮放", "自动 MAX 单位转换后的额外缩放", "MAX 単位の自動変換後の追加スケール", "Escala adicional tras la conversión automática de unidades MAX", "Échelle supplémentaire après la conversion automatique des unités MAX", "Escala adicional após a conversão automática de unidades MAX"),
    ("Image Search", "影像搜尋", "图像搜索", "画像検索", "Buscar imágenes", "Recherche d’images", "Busca de imagens"),
    ("Search subdirectories for any associated images (Warning, may be slow)", "在子目錄搜尋相關影像（注意：可能較慢）", "在子目录搜索相关图像（注意：可能较慢）", "サブディレクトリ内の関連画像を検索（注意：遅くなる場合あり）", "Busca imágenes asociadas en subdirectorios (aviso: puede ser lento)", "Recherche les images associées dans les sous-dossiers (attention, peut être lent)", "Busca imagens associadas em subpastas (aviso: pode ser lento)"),
    ("Search subdirectories for associated images", "在子目錄搜尋相關影像", "在子目录搜索相关图像", "サブディレクトリ内の関連画像を検索", "Busca imágenes asociadas en subdirectorios", "Recherche les images associées dans les sous-dossiers", "Busca imagens associadas em subpastas"),
    ("Search extracted subdirectories for associated images (may be slow)", "在解壓後的子目錄搜尋相關影像（可能較慢）", "在解压后的子目录搜索相关图像（可能较慢）", "展開後のサブディレクトリで関連画像を検索（遅くなる場合あり）", "Busca imágenes asociadas en subdirectorios extraídos (puede ser lento)", "Recherche les images associées dans les sous-dossiers extraits (peut être lent)", "Busca imagens associadas em subpastas extraídas (pode ser lento)"),
    ("Object Filter", "物件篩選", "物体筛选", "オブジェクトフィルター", "Filtro de objetos", "Filtre d’objets", "Filtro de objetos"),
    ("Object types to import", "要匯入的物件類型", "要导入的物体类型", "インポートするオブジェクトの種類", "Tipos de objeto a importar", "Types d’objets à importer", "Tipos de objeto a importar"),
    ("Material", "材質", "材质", "マテリアル", "Material", "Matériau", "Material"),
    ("UV Maps", "UV 貼圖", "UV 贴图", "UV マップ", "Mapas UV", "Cartes UV", "Mapas UV"),
    ("Primitive", "基本體", "基本体", "プリミティブ", "Primitiva", "Primitive", "Primitiva"),
    ("Empty", "空物件", "空物体", "エンプティ", "Vacío", "Vide", "Vazio"),
    ("Armature", "骨架", "骨架", "アーマチュア", "Armadura", "Armature", "Armadura"),
    ("Lights", "燈光", "灯光", "ライト", "Luces", "Lumières", "Luzes"),
    ("Collection", "集合", "集合", "コレクション", "Colección", "Collection", "Coleção"),
    ("Create a new collection", "建立新集合", "创建新集合", "新しいコレクションを作成", "Crear una colección nueva", "Créer une nouvelle collection", "Criar uma nova coleção"),
    ("Create a source-named collection for imported objects", "為匯入物件建立以來源命名的集合", "为导入物体创建以来源命名的集合", "インポートしたオブジェクト用にソース名のコレクションを作成", "Crea una colección con el nombre del origen para los objetos importados", "Crée une collection nommée d’après la source pour les objets importés", "Cria uma coleção com o nome da origem para os objetos importados"),
    ("Create a separate collection for each selected MAX file", "為每個選取的 MAX 檔建立獨立集合", "为每个选定的 MAX 文件创建独立集合", "選択した各 MAX ファイルごとに別のコレクションを作成", "Crea una colección aparte por cada archivo MAX seleccionado", "Crée une collection distincte pour chaque fichier MAX sélectionné", "Cria uma coleção separada para cada arquivo MAX selecionado"),
    ("Rename Shader Nodes", "重新命名著色器節點", "重命名着色器节点", "シェーダーノード名を変更", "Renombrar nodos de sombreado", "Renommer les nœuds de shader", "Renomear nós de shader"),
    ("Replace Blender's native Shader Node names with MAX material and map names", "以 MAX 材質與貼圖名稱取代 Blender 原生著色器節點名稱", "以 MAX 材质与贴图名称替换 Blender 原生着色器节点名称", "Blender 標準のシェーダーノード名を MAX のマテリアル／マップ名に置き換え", "Sustituye los nombres nativos de nodos de sombreado de Blender por los de materiales y mapas de MAX", "Remplace les noms natifs des nœuds de shader Blender par les noms de matériaux et de maps MAX", "Substitui os nomes nativos dos nós de shader do Blender pelos nomes de materiais e mapas do MAX"),
    ("Replace Blender's native Shader Node names with MAX material and map names; disable this to keep Blender's original node names", "以 MAX 材質與貼圖名稱取代 Blender 原生著色器節點名稱；停用則保留 Blender 原始節點名稱", "以 MAX 材质与贴图名称替换 Blender 原生着色器节点名称；禁用则保留 Blender 原始节点名称", "Blender 標準のシェーダーノード名を MAX のマテリアル／マップ名に置き換え。無効にすると元のノード名を維持", "Sustituye los nombres nativos de nodos de sombreado de Blender por los de materiales y mapas de MAX; desactívelo para conservar los nombres originales de Blender", "Remplace les noms natifs des nœuds de shader Blender par les noms de matériaux et de maps MAX ; désactivez pour conserver les noms d’origine de Blender", "Substitui os nomes nativos dos nós de shader do Blender pelos nomes de materiais e mapas do MAX; desative para manter os nomes originais do Blender"),
    ("Apply Matrix", "套用矩陣", "应用矩阵", "行列を適用", "Aplicar matriz", "Appliquer la matrice", "Aplicar matriz"),
    ("Use matrix to transform the objects", "使用矩陣變換物件", "使用矩阵变换物体", "行列でオブジェクトを変換", "Usa la matriz para transformar los objetos", "Utilise la matrice pour transformer les objets", "Usa a matriz para transformar os objetos"),
    ("Use the MAX matrices to transform imported objects", "使用 MAX 矩陣變換匯入的物件", "使用 MAX 矩阵变换导入的物体", "MAX の行列でインポートしたオブジェクトを変換", "Usa las matrices de MAX para transformar los objetos importados", "Utilise les matrices MAX pour transformer les objets importés", "Usa as matrizes do MAX para transformar os objetos importados"),
    ("Preserve Original Quad Topology", "保留原始四邊面拓撲", "保留原始四边面拓扑", "元の四角形トポロジーを保持", "Conservar la topología de quads original", "Conserver la topologie de quads d’origine", "Preservar a topologia de quads original"),
    ("Preserve Original Gamma 2.2", "保留原始 Gamma 2.2", "保留原始 Gamma 2.2", "元の Gamma 2.2 を保持", "Conservar Gamma 2.2 original", "Conserver le Gamma 2.2 d’origine", "Preservar Gamma 2.2 original"),
    ("Keep the original 3ds Max polygon and quad boundaries whenever the source mesh stores them", "在來源網格有儲存時保留原始 3ds Max 多邊形與四邊面邊界", "在源网格有存储时保留原始 3ds Max 多边形与四边面边界", "ソースメッシュに保存されている場合は、元の 3ds Max ポリゴンと四角形境界を保持します", "Conserva los límites de polígonos y quads originales de 3ds Max cuando la malla de origen los contiene", "Conserve les limites de polygones et de quads 3ds Max d’origine lorsque le maillage source les contient", "Mantém os limites originais de polígonos e quads do 3ds Max quando a malha de origem os contém"),
    ("Place at 3D Cursor", "放置於 3D 游標", "放置于 3D 游标", "3D カーソルに配置", "Colocar en el cursor 3D", "Placer sur le curseur 3D", "Colocar no cursor 3D"),
    ("Offset imported top-level objects so the MAX scene origin is placed at the 3D Cursor", "偏移匯入的頂層物件，使 MAX 場景原點對齊 3D 游標", "偏移导入的顶层物体，使 MAX 场景原点对齐 3D 游标", "インポートした最上位オブジェクトをオフセットし、MAX シーン原点を 3D カーソルに合わせる", "Desplaza los objetos de nivel superior importados para colocar el origen de la escena MAX en el cursor 3D", "Décale les objets de premier niveau importés pour placer l’origine de la scène MAX sur le curseur 3D", "Desloca os objetos de nível superior importados para colocar a origem da cena MAX no cursor 3D"),
    ("Additional Image Search Root", "額外影像搜尋根目錄", "额外图像搜索根目录", "追加の画像検索ルート", "Raíz adicional de búsqueda de imágenes", "Racine supplémentaire de recherche d’images", "Raiz adicional de busca de imagens"),
    ("Optional archive root used to locate extracted textures", "用於尋找解壓貼圖的選擇性壓縮檔根目錄", "用于查找解压贴图的可选压缩包根目录", "展開テクスチャを探すための任意のアーカイブルート", "Raíz de archivo opcional para localizar texturas extraídas", "Racine d’archive optionnelle pour localiser les textures extraites", "Raiz de arquivo opcional para localizar texturas extraídas"),
    ("Archive Temporary Directory", "壓縮檔暫存目錄", "压缩包临时目录", "アーカイブ一時ディレクトリ", "Directorio temporal del archivo", "Dossier temporaire de l’archive", "Diretório temporário do arquivo"),
    ("Verified extracted archive directory for post-import cleanup", "已驗證的解壓目錄，供匯入後清理使用", "已验证的解压目录，供导入后清理使用", "インポート後のクリーンアップ用に検証済みの展開ディレクトリ", "Directorio de archivo extraído verificado para limpieza posterior", "Dossier d’archive extrait vérifié pour le nettoyage post-import", "Diretório de arquivo extraído verificado para limpeza pós-importação"),

    # --- Preferences ---
    ("Default settings used by every MAX import entry point.", "套用於所有 MAX 匯入入口的預設設定。", "应用于所有 MAX 导入入口的默认设置。", "すべての MAX インポート入口で使う既定設定です。", "Ajustes predeterminados usados por cada punto de entrada de importación MAX.", "Paramètres par défaut utilisés par chaque point d’entrée d’import MAX.", "Configurações padrão usadas por cada ponto de entrada de importação MAX."),
    ("Use Background Import", "使用背景匯入", "使用后台导入", "バックグラウンドインポートを使用", "Usar importación en segundo plano", "Utiliser l’import en arrière-plan", "Usar importação em segundo plano"),
    ("Import MAX files in a separate Blender process so the current window remains responsive", "在獨立的 Blender 程序中匯入 MAX 檔，讓目前視窗保持回應", "在独立的 Blender 进程中导入 MAX 文件，使当前窗口保持响应", "別の Blender プロセスで MAX をインポートし、現在のウィンドウの応答性を維持", "Importa archivos MAX en un proceso de Blender aparte para que la ventana actual siga respondiendo", "Importe les fichiers MAX dans un processus Blender séparé pour garder la fenêtre actuelle réactive", "Importa arquivos MAX em um processo Blender separado para manter a janela atual responsiva"),
    ("Show Import Options", "顯示匯入選項", "显示导入选项", "インポートオプションを表示", "Mostrar opciones de importación", "Afficher les options d’import", "Mostrar opções de importação"),
    ("Show the Include and Transform options before importing an asset whose file path is already known; when disabled, use the settings below immediately", "在匯入已知路徑的資產前顯示「包含」與「變換」選項；停用時直接使用下方設定", "在导入已知路径的资产前显示“包含”与“变换”选项；禁用时直接使用下方设置", "パスが既知のアセットをインポートする前に「含める」「トランスフォーム」を表示。無効時は下の設定をすぐ使う", "Muestra las opciones Incluir y Transformar antes de importar un activo cuya ruta ya se conoce; si se desactiva, usa de inmediato los ajustes de abajo", "Affiche les options Inclure et Transformer avant d’importer un asset dont le chemin est déjà connu ; si désactivé, utilise immédiatement les réglages ci-dessous", "Mostra as opções Incluir e Transformar antes de importar um asset cujo caminho já é conhecido; se desativado, usa imediatamente as configurações abaixo"),
    ("Viewport N-panel", "視埠 N 面板", "视口 N 面板", "ビューポート N パネル", "Panel N de la vista", "Panneau N de la vue", "Painel N da viewport"),
    ("Show MAX import and asset controls in the 3D Viewport sidebar", "在 3D 視埠側邊欄顯示 MAX 匯入與資產控制", "在 3D 视口侧边栏显示 MAX 导入与资产控制", "3D ビューポートのサイドバーに MAX のインポート／アセット操作を表示", "Muestra los controles de importación y assets MAX en la barra lateral de la Vista 3D", "Affiche les contrôles d’import et d’assets MAX dans la barre latérale de la Vue 3D", "Mostra os controles de importação e assets MAX na barra lateral da Viewport 3D"),
    ("Blender Asset Library", "Blender 資產庫", "Blender 资产库", "Blender アセットライブラリ", "Biblioteca de assets de Blender", "Bibliothèque d’assets Blender", "Biblioteca de assets do Blender"),
    ("Automatically replace a native Asset Browser area with Max Asset when a synchronized Max Asset library path is selected", "選取已同步的 Max Asset 資產庫路徑時，自動將原生資產瀏覽器區域換成 Max Asset", "选择已同步的 Max Asset 资产库路径时，自动将原生资产浏览器区域换成 Max Asset", "同期済みの Max Asset ライブラリパスを選ぶと、標準のアセットブラウザー領域を Max Asset に置き換え", "Sustituye automáticamente un área del Navegador de assets nativo por Max Asset al seleccionar una ruta de biblioteca Max Asset sincronizada", "Remplace automatiquement une zone du Navigateur d’assets natif par Max Asset lorsqu’un chemin de bibliothèque Max Asset synchronisé est sélectionné", "Substitui automaticamente uma área do Navegador de assets nativo por Max Asset ao selecionar um caminho de biblioteca Max Asset sincronizado"),
    ("Temporary Files", "暫存檔案", "临时文件", "一時ファイル", "Archivos temporales", "Fichiers temporaires", "Arquivos temporários"),
    ("Folder used for archive extraction and background-import work files; leave empty to use Blender's temporary folder", "用於壓縮檔解壓與背景匯入工作檔的資料夾；留空則使用 Blender 暫存資料夾", "用于压缩包解压与后台导入工作文件的文件夹；留空则使用 Blender 临时文件夹", "アーカイブ展開とバックグラウンドインポート作業用フォルダー。空なら Blender の一時フォルダーを使用", "Carpeta para extracción de archivos y ficheros de importación en segundo plano; déjela vacía para usar la carpeta temporal de Blender", "Dossier pour l’extraction d’archives et les fichiers de travail d’import en arrière-plan ; laissez vide pour le dossier temporaire de Blender", "Pasta para extração de arquivos e arquivos de trabalho da importação em segundo plano; deixe vazio para usar a pasta temporária do Blender"),
    ("Folder used for the conversion cache, archive extraction, and background-import work files; leave empty to use Blender's temporary folder", "用於轉換快取、壓縮檔解壓與背景匯入工作檔的資料夾；留空則使用 Blender 暫存資料夾", "用于转换缓存、压缩包解压与后台导入工作文件的文件夹；留空则使用 Blender 临时文件夹", "変換キャッシュ、アーカイブ展開、バックグラウンドインポート作業用フォルダー。空なら Blender の一時フォルダーを使用", "Carpeta para la caché de conversión, la extracción de archivos y los ficheros de importación en segundo plano; déjela vacía para usar la carpeta temporal de Blender", "Dossier pour le cache de conversion, l’extraction d’archives et les fichiers de travail d’import en arrière-plan ; laissez vide pour le dossier temporaire de Blender", "Pasta para cache de conversão, extração de arquivos e arquivos de trabalho da importação em segundo plano; deixe vazio para usar a pasta temporária do Blender"),
    ("Delete Temporary Files After Import", "匯入後刪除暫存檔案", "导入后删除临时文件", "インポート後に一時ファイルを削除", "Eliminar archivos temporales tras importar", "Supprimer les fichiers temporaires après l’import", "Excluir arquivos temporários após importar"),
    ("Embed archive images and IES profiles, then remove this import's extracted and background work files after it completes", "嵌入壓縮檔影像與 IES 檔，並在匯入完成後移除此次解壓與背景工作檔", "嵌入压缩包图像与 IES 文件，并在导入完成后移除此次解压与后台工作文件", "アーカイブ画像と IES を埋め込み、完了後にこのインポートの展開／作業ファイルを削除", "Incrusta imágenes del archivo e IES y elimina los ficheros extraídos y de trabajo de esta importación al terminar", "Intègre les images d’archive et les IES, puis supprime les fichiers extraits et de travail de cet import une fois terminé", "Incorpora imagens do arquivo e perfis IES e remove os arquivos extraídos e de trabalho desta importação ao concluir"),
    ("MAX Asset Paths", "MAX 資產路徑", "MAX 资产路径", "MAX アセットパス", "Rutas de assets MAX", "Chemins d’assets MAX", "Caminhos de assets MAX"),
    ("Asset Path", "資產路徑", "资产路径", "アセットパス", "Ruta de asset", "Chemin d’asset", "Caminho de asset"),
    ("Subfolders", "子資料夾", "子文件夹", "サブフォルダー", "Subcarpetas", "Sous-dossiers", "Subpastas"),
    ("Include assets inside subfolders", "包含子資料夾內的資產", "包含子文件夹内的资产", "サブフォルダー内のアセットも含める", "Incluye assets dentro de subcarpetas", "Inclut les assets des sous-dossiers", "Inclui assets dentro de subpastas"),
    ("Include Subfolders", "包含子資料夾", "包含子文件夹", "サブフォルダーを含める", "Incluir subcarpetas", "Inclure les sous-dossiers", "Incluir subpastas"),
    ("Classify by Subfolders", "依子資料夾分類", "按子文件夹分类", "サブフォルダーで分類", "Clasificar por subcarpetas", "Classer par sous-dossiers", "Classificar por subpastas"),
    ("Use folders below each MAX asset path as browser categories", "將每個 MAX 資產路徑下的資料夾用作瀏覽器分類", "将每个 MAX 资产路径下的文件夹用作浏览器分类", "各 MAX アセットパス配下のフォルダーをブラウザーのカテゴリーとして使用", "Usa las carpetas de cada ruta de assets MAX como categorías del navegador", "Utilise les dossiers sous chaque chemin d’assets MAX comme catégories du navigateur", "Usa as pastas em cada caminho de assets MAX como categorias do navegador"),
    ("Add to Blender Asset Browser", "加入 Blender 資產瀏覽器", "加入 Blender 资产浏览器", "Blender アセットブラウザーに追加", "Añadir al Navegador de assets de Blender", "Ajouter au Navigateur d’assets Blender", "Adicionar ao Navegador de assets do Blender"),
    ("Register this MAX asset folder as a library in Blender's native Asset Browser", "將此 MAX 資產資料夾註冊為 Blender 原生資產瀏覽器的資產庫", "将此 MAX 资产文件夹注册为 Blender 原生资产浏览器的资产库", "この MAX アセットフォルダーを Blender 標準アセットブラウザーのライブラリとして登録", "Registra esta carpeta de assets MAX como biblioteca en el Navegador de assets nativo de Blender", "Enregistre ce dossier d’assets MAX comme bibliothèque dans le Navigateur d’assets natif de Blender", "Registra esta pasta de assets MAX como biblioteca no Navegador de assets nativo do Blender"),
    ("Asset Browser Name", "資產瀏覽器名稱", "资产浏览器名称", "アセットブラウザー名", "Nombre en el Navegador de assets", "Nom dans le Navigateur d’assets", "Nome no Navegador de assets"),
    ("Name shown for this path in Blender's native Asset Browser", "在 Blender 原生資產瀏覽器中顯示此路徑的名稱", "在 Blender 原生资产浏览器中显示此路径的名称", "Blender 標準アセットブラウザーでこのパスに表示する名前", "Nombre mostrado para esta ruta en el Navegador de assets nativo de Blender", "Nom affiché pour ce chemin dans le Navigateur d’assets natif de Blender", "Nome mostrado para este caminho no Navegador de assets nativo do Blender"),
    ("Maximum Assets", "資產數量上限", "资产数量上限", "アセット数上限", "Máximo de assets", "Nombre max. d’assets", "Máximo de assets"),
    ("Safety limit for one browser scan", "單次瀏覽器掃描的安全上限", "单次浏览器扫描的安全上限", "1 回のブラウザー走査の安全上限", "Límite de seguridad por exploración del navegador", "Limite de sécurité pour une analyse du navigateur", "Limite de segurança para uma varredura do navegador"),
    ("MAX Asset Preview Size", "MAX 資產預覽大小", "MAX 资产预览大小", "MAX アセットプレビューサイズ", "Tamaño de vista previa de assets MAX", "Taille d’aperçu des assets MAX", "Tamanho da pré-visualização de assets MAX"),
    ("Thumbnail card size in the embedded MAX Asset Browser", "內嵌 MAX 資產瀏覽器中的縮圖卡片大小", "嵌入式 MAX 资产浏览器中的缩略图卡片大小", "埋め込み MAX アセットブラウザーのサムネイルカードサイズ", "Tamaño de la tarjeta en miniatura del Navegador de assets MAX integrado", "Taille des cartes miniature dans le Navigateur d’assets MAX intégré", "Tamanho do cartão de miniatura no Navegador de assets MAX embutido"),
    ("Texture Preview Size", "貼圖預覽大小", "贴图预览大小", "テクスチャプレビューサイズ", "Tamaño de vista previa de texturas", "Taille d’aperçu des textures", "Tamanho da pré-visualização de texturas"),
    ("Thumbnail card size in the full-window archive texture browser", "全視窗壓縮檔貼圖瀏覽器中的縮圖卡片大小", "全窗口压缩包贴图浏览器中的缩略图卡片大小", "全画面アーカイブテクスチャブラウザーのサムネイルカードサイズ", "Tamaño de la tarjeta en miniatura del navegador de texturas de archivo a pantalla completa", "Taille des cartes miniature du navigateur de textures d’archive en plein écran", "Tamanho do cartão de miniatura no navegador de texturas de arquivo em tela cheia"),
    ("Open Path", "開啟路徑", "打开路径", "パスを開く", "Abrir ruta", "Ouvrir le chemin", "Abrir caminho"),
    ("Blender Asset Browser", "Blender 資產瀏覽器", "Blender 资产浏览器", "Blender アセットブラウザー", "Navegador de assets de Blender", "Navigateur d’assets Blender", "Navegador de assets do Blender"),
    ("Library Name", "資產庫名稱", "资产库名称", "ライブラリ名", "Nombre de biblioteca", "Nom de bibliothèque", "Nome da biblioteca"),
    ("Refresh Assets", "重新整理資產", "刷新资产", "アセットを更新", "Actualizar assets", "Actualiser les assets", "Atualizar assets"),

    # --- Asset browser UI ---
    ("Asset Browser", "資產瀏覽器", "资产浏览器", "アセットブラウザー", "Navegador de assets", "Navigateur d’assets", "Navegador de assets"),
    ("Max Asset Browser", "Max 資產瀏覽器", "Max 资产浏览器", "Max アセットブラウザー", "Navegador de assets Max", "Navigateur d’assets Max", "Navegador de assets Max"),
    ("Open Max Asset", "開啟 Max Asset", "打开 Max Asset", "Max Asset を開く", "Abrir Max Asset", "Ouvrir Max Asset", "Abrir Max Asset"),
    ("Load Assets", "載入資產", "加载资产", "アセットを読み込む", "Cargar assets", "Charger les assets", "Carregar assets"),
    ("Loading Assets", "正在載入資產", "正在加载资产", "アセットを読み込み中", "Cargando assets", "Chargement des assets", "Carregando assets"),
    ("Loading cached asset index", "正在載入快取資產索引", "正在加载缓存资产索引", "キャッシュ済みアセット索引を読み込み中", "Cargando el índice de assets en caché", "Chargement de l’index des assets en cache", "Carregando o índice de assets em cache"),
    ("Assets load only when requested", "資產只會在要求時載入", "资产仅在请求时加载", "アセットは要求時にのみ読み込まれます", "Los assets solo se cargan cuando se solicitan", "Les assets ne sont chargés qu’à la demande", "Os assets são carregados somente quando solicitados"),
    ("Open Max Browser", "開啟 Max 瀏覽器", "打开 Max 浏览器", "Max ブラウザーを開く", "Abrir navegador Max", "Ouvrir le navigateur Max", "Abrir navegador Max"),
    ("Open Max Asset in a separate window from the 3D Viewport, or use the current native Asset Browser area", "從 3D 視埠以獨立視窗開啟 Max Asset，或使用目前原生資產瀏覽器區域", "从 3D 视口以独立窗口打开 Max Asset，或使用当前原生资产浏览器区域", "3D ビューポートから別ウィンドウで Max Asset を開くか、現在の標準アセットブラウザー領域を使用", "Abre Max Asset en una ventana aparte desde la Vista 3D, o usa el área actual del Navegador de assets nativo", "Ouvre Max Asset dans une fenêtre séparée depuis la Vue 3D, ou utilise la zone actuelle du Navigateur d’assets natif", "Abre o Max Asset em uma janela separada a partir da Viewport 3D, ou usa a área atual do Navegador de assets nativo"),
    ("Back to Asset Browser", "返回資產瀏覽器", "返回资产浏览器", "アセットブラウザーに戻る", "Volver al Navegador de assets", "Retour au Navigateur d’assets", "Voltar ao Navegador de assets"),
    ("Close the separate Max Browser window or restore its Asset Browser", "關閉獨立的 Max 瀏覽器視窗或還原其資產瀏覽器", "关闭独立的 Max 浏览器窗口或还原其资产浏览器", "別ウィンドウの Max ブラウザーを閉じるか、アセットブラウザーを復元", "Cierra la ventana separada del navegador Max o restaura su Navegador de assets", "Ferme la fenêtre séparée du navigateur Max ou restaure son Navigateur d’assets", "Fecha a janela separada do navegador Max ou restaura seu Navegador de assets"),
    ("Asset Settings", "資產設定", "资产设置", "アセット設定", "Ajustes de assets", "Paramètres d’assets", "Configurações de assets"),
    ("Import Selected", "匯入所選", "导入所选", "選択をインポート", "Importar selección", "Importer la sélection", "Importar seleção"),
    ("Import Selected Asset", "匯入所選資產", "导入所选资产", "選択したアセットをインポート", "Importar asset seleccionado", "Importer l’asset sélectionné", "Importar asset selecionado"),
    ("Enable SKP Editor to import SketchUp assets", "請啟用 SKP Editor 以匯入 SketchUp 資產", "请启用 SKP Editor 以导入 SketchUp 资产", "SketchUp アセットをインポートするには SKP Editor を有効にしてください", "Activa SKP Editor para importar assets de SketchUp", "Activez SKP Editor pour importer les assets SketchUp", "Ative o SKP Editor para importar assets do SketchUp"),
    ("Import the selected MAX asset", "匯入所選的 MAX 資產", "导入所选的 MAX 资产", "選択した MAX アセットをインポート", "Importa el asset MAX seleccionado", "Importe l’asset MAX sélectionné", "Importa o asset MAX selecionado"),
    ("Windows Explorer", "Windows 檔案總管", "Windows 资源管理器", "Windows エクスプローラー", "Explorador de Windows", "Explorateur Windows", "Explorador do Windows"),
    ("Install Windows Right-click Menu", "安裝 Windows 右鍵選單", "安装 Windows 右键菜单", "Windows 右クリックメニューをインストール", "Instalar menú contextual de Windows", "Installer le menu contextuel Windows", "Instalar menu de contexto do Windows"),
    ("Remove Windows Right-click Menu", "移除 Windows 右鍵選單", "移除 Windows 右键菜单", "Windows 右クリックメニューを削除", "Quitar menú contextual de Windows", "Supprimer le menu contextuel Windows", "Remover menu de contexto do Windows"),
    ("Show in Explorer", "在檔案總管中顯示", "在资源管理器中显示", "エクスプローラーで表示", "Mostrar en el Explorador", "Afficher dans l’Explorateur", "Mostrar no Explorer"),
    ("Show Asset in Explorer", "在檔案總管中顯示資產", "在资源管理器中显示资产", "アセットをエクスプローラーで表示", "Mostrar asset en el Explorador", "Afficher l’asset dans l’Explorateur", "Mostrar asset no Explorer"),
    ("Open the containing folder and select the current asset in Windows Explorer", "開啟所在資料夾並在 Windows 檔案總管中選取目前資產", "打开所在文件夹并在 Windows 资源管理器中选择当前资产", "格納フォルダーを開き、Windows エクスプローラーで現在のアセットを選択", "Abre la carpeta contenedora y selecciona el asset actual en el Explorador de Windows", "Ouvre le dossier parent et sélectionne l’asset actuel dans l’Explorateur Windows", "Abre a pasta contêiner e seleciona o asset atual no Explorador do Windows"),
    ("Relink Textures", "重新連結貼圖", "重新链接贴图", "テクスチャを再リンク", "Reenlazar texturas", "Relier les textures", "Religar texturas"),
    ("Relink Missing MAX Textures", "重新連結遺失的 MAX 貼圖", "重新链接丢失的 MAX 贴图", "不足している MAX テクスチャを再リンク", "Reenlazar texturas MAX faltantes", "Relier les textures MAX manquantes", "Religar texturas MAX ausentes"),
    ("Choose a folder and restore empty Image Texture nodes created for missing MAX bitmaps", "選擇資料夾並還原因遺失 MAX 點陣圖而建立的空白影像貼圖節點", "选择文件夹并还原因丢失 MAX 位图而创建的空白图像纹理节点", "フォルダーを選び、不足 MAX ビットマップ用に作られた空の Image Texture ノードを復元", "Elige una carpeta y restaura nodos Image Texture vacíos creados por bitmaps MAX faltantes", "Choisissez un dossier et restaurez les nœuds Image Texture vides créés pour les bitmaps MAX manquants", "Escolha uma pasta e restaure nós Image Texture vazios criados para bitmaps MAX ausentes"),
    ("Importer Settings", "匯入器設定", "导入器设置", "インポーター設定", "Ajustes del importador", "Paramètres de l’importateur", "Configurações do importador"),
    ("Open and focus the MaxAsset preferences", "開啟並聚焦 MaxAsset 偏好設定", "打开并聚焦 MaxAsset 偏好设置", "MaxAsset のプリファレンスを開いてフォーカス", "Abre y enfoca las preferencias de MaxAsset", "Ouvre et active les préférences MaxAsset", "Abre e foca as preferências do MaxAsset"),
    ("Background Import", "背景匯入", "后台导入", "バックグラウンドインポート", "Importación en segundo plano", "Import en arrière-plan", "Importação em segundo plano"),
    ("Thumbnail Size", "縮圖大小", "缩略图大小", "サムネイルサイズ", "Tamaño de miniatura", "Taille des miniatures", "Tamanho da miniatura"),
    ("No Assets", "沒有資產", "没有资产", "アセットなし", "Sin assets", "Aucun asset", "Nenhum asset"),
    ("First Asset", "第一個資產", "第一个资产", "最初のアセット", "Primer asset", "Premier asset", "Primeiro asset"),
    ("Last Asset", "最後一個資產", "最后一个资产", "最後のアセット", "Último asset", "Dernier asset", "Último asset"),
    ("MAX Asset Path", "MAX 資產路徑", "MAX 资产路径", "MAX アセットパス", "Ruta de asset MAX", "Chemin d’asset MAX", "Caminho de asset MAX"),
    ("Search Assets", "搜尋資產", "搜索资产", "アセットを検索", "Buscar assets", "Rechercher des assets", "Buscar assets"),
    ("Show assets from all paths or one configured path", "顯示所有路徑或單一設定路徑中的資產", "显示所有路径或单一配置路径中的资产", "すべてのパス、または設定済みの 1 パスからアセットを表示", "Muestra assets de todas las rutas o de una ruta configurada", "Affiche les assets de tous les chemins ou d’un chemin configuré", "Mostra assets de todos os caminhos ou de um caminho configurado"),
    ("MAX Assets", "MAX 資產", "MAX 资产", "MAX アセット", "Assets MAX", "Assets MAX", "Assets MAX"),
    ("Drop MAX Asset", "放置 MAX 資產", "放置 MAX 资产", "MAX アセットをドロップ", "Soltar asset MAX", "Déposer un asset MAX", "Soltar asset MAX"),
    ("Import a MAX asset at the viewport drop location", "在視埠放置位置匯入 MAX 資產", "在视口放置位置导入 MAX 资产", "ビューポートのドロップ位置に MAX アセットをインポート", "Importa un asset MAX en la ubicación de soltar de la vista", "Importe un asset MAX à l’emplacement de dépôt dans la vue", "Importa um asset MAX na posição de soltar da viewport"),
    ("Select MAX Asset", "選取 MAX 資產", "选择 MAX 资产", "MAX アセットを選択", "Seleccionar asset MAX", "Sélectionner l’asset MAX", "Selecionar asset MAX"),
    ("Select this asset without closing the browser", "選取此資產但不關閉瀏覽器", "选择此资产但不关闭浏览器", "ブラウザーを閉じずにこのアセットを選択", "Selecciona este asset sin cerrar el navegador", "Sélectionne cet asset sans fermer le navigateur", "Seleciona este asset sem fechar o navegador"),
    ("Set MAX Asset Path", "設定 MAX 資產路徑", "设置 MAX 资产路径", "MAX アセットパスを設定", "Definir ruta de asset MAX", "Définir le chemin d’asset MAX", "Definir caminho de asset MAX"),
    ("Add Asset Path", "新增資產路徑", "添加资产路径", "アセットパスを追加", "Añadir ruta de asset", "Ajouter un chemin d’asset", "Adicionar caminho de asset"),
    ("Add a folder to the 3DsMax Asset Browser", "將資料夾加入 3DsMax 資產瀏覽器", "将文件夹加入 3DsMax 资产浏览器", "フォルダーを 3DsMax アセットブラウザーに追加", "Añade una carpeta al Navegador de assets 3DsMax", "Ajoute un dossier au Navigateur d’assets 3DsMax", "Adiciona uma pasta ao Navegador de assets 3DsMax"),
    ("Remove Asset Path", "移除資產路徑", "移除资产路径", "アセットパスを削除", "Quitar ruta de asset", "Retirer le chemin d’asset", "Remover caminho de asset"),
    ("Remove the selected folder from the asset browser", "從資產瀏覽器移除所選資料夾", "从资产浏览器移除所选文件夹", "選択したフォルダーをアセットブラウザーから削除", "Quita la carpeta seleccionada del navegador de assets", "Retire le dossier sélectionné du navigateur d’assets", "Remove a pasta selecionada do navegador de assets"),
    ("Move Asset Path", "移動資產路徑", "移动资产路径", "アセットパスを移動", "Mover ruta de asset", "Déplacer le chemin d’asset", "Mover caminho de asset"),
    ("Change the scan and menu order of the selected path", "變更所選路徑的掃描與選單順序", "更改所选路径的扫描与菜单顺序", "選択パスの走査とメニュー順を変更", "Cambia el orden de exploración y de menú de la ruta seleccionada", "Change l’ordre d’analyse et de menu du chemin sélectionné", "Altera a ordem de varredura e de menu do caminho selecionado"),
    ("Open Asset Path", "開啟資產路徑", "打开资产路径", "アセットパスを開く", "Abrir ruta de asset", "Ouvrir le chemin d’asset", "Abrir caminho de asset"),
    ("Open the selected MAX asset folder in Explorer", "在檔案總管中開啟所選 MAX 資產資料夾", "在资源管理器中打开所选 MAX 资产文件夹", "選択した MAX アセットフォルダーをエクスプローラーで開く", "Abre la carpeta de assets MAX seleccionada en el Explorador", "Ouvre le dossier d’assets MAX sélectionné dans l’Explorateur", "Abre a pasta de assets MAX selecionada no Explorer"),
    ("Open Asset Path Settings", "開啟資產路徑設定", "打开资产路径设置", "アセットパス設定を開く", "Abrir ajustes de rutas de assets", "Ouvrir les paramètres de chemins d’assets", "Abrir configurações de caminhos de assets"),
    ("Refresh 3DsMax Assets", "重新整理 3DsMax 資產", "刷新 3DsMax 资产", "3DsMax アセットを更新", "Actualizar assets 3DsMax", "Actualiser les assets 3DsMax", "Atualizar assets 3DsMax"),
    ("Scan all enabled asset paths", "掃描所有已啟用的資產路徑", "扫描所有已启用的资产路径", "有効なアセットパスをすべて走査", "Explora todas las rutas de assets habilitadas", "Analyse tous les chemins d’assets activés", "Varre todos os caminhos de assets habilitados"),
    ("Toggle MAX Settings", "切換 MAX 設定", "切换 MAX 设置", "MAX 設定を切り替え", "Alternar ajustes MAX", "Basculer les réglages MAX", "Alternar configurações MAX"),
    ("Toggle MAX Import Settings", "切換 MAX 匯入設定", "切换 MAX 导入设置", "MAX インポート設定を切り替え", "Alternar ajustes de importación MAX", "Basculer les paramètres d’import MAX", "Alternar configurações de importação MAX"),
    ("Toggle MAX Asset Paths", "切換 MAX 資產路徑", "切换 MAX 资产路径", "MAX アセットパスを切り替え", "Alternar rutas de assets MAX", "Basculer les chemins d’assets MAX", "Alternar caminhos de assets MAX"),
    ("Sync Max Asset Libraries", "同步 Max Asset 資產庫", "同步 Max Asset 资产库", "Max Asset ライブラリを同期", "Sincronizar bibliotecas Max Asset", "Synchroniser les bibliothèques Max Asset", "Sincronizar bibliotecas Max Asset"),
    ("Synchronize opted-in MAX paths with Blender's native Asset Libraries", "將已啟用的 MAX 路徑與 Blender 原生資產庫同步", "将已启用的 MAX 路径与 Blender 原生资产库同步", "オプトインした MAX パスを Blender 標準アセットライブラリと同期", "Sincroniza las rutas MAX activadas con las bibliotecas de assets nativas de Blender", "Synchronise les chemins MAX activés avec les bibliothèques d’assets natives de Blender", "Sincroniza os caminhos MAX ativados com as bibliotecas de assets nativas do Blender"),
    ("Texture Folder", "貼圖資料夾", "贴图文件夹", "テクスチャフォルダー", "Carpeta de texturas", "Dossier de textures", "Pasta de texturas"),
    ("Search Subfolders", "搜尋子資料夾", "搜索子文件夹", "サブフォルダーを検索", "Buscar en subcarpetas", "Rechercher dans les sous-dossiers", "Buscar em subpastas"),

    # --- Archive / ZIP UI ---
    ("MAX Archive Import", "MAX 壓縮檔匯入", "MAX 压缩包导入", "MAX アーカイブインポート", "Importación de archivo MAX", "Import d’archive MAX", "Importação de arquivo MAX"),
    ("Paste Clipboard", "貼上剪貼簿", "粘贴剪贴板", "クリップボードを貼り付け", "Pegar portapapeles", "Coller le presse-papiers", "Colar área de transferência"),
    ("Paste Clipboard and Import", "貼上剪貼簿並匯入", "粘贴剪贴板并导入", "クリップボードを貼り付けてインポート", "Pegar portapapeles e importar", "Coller le presse-papiers et importer", "Colar área de transferência e importar"),
    ("Import MAX, ZIP, MAXZIP, 7Z, or RAR files copied in Windows Explorer", "匯入在 Windows 檔案總管中複製的 MAX、ZIP、MAXZIP、7Z 或 RAR 檔", "导入在 Windows 资源管理器中复制的 MAX、ZIP、MAXZIP、7Z 或 RAR 文件", "Windows エクスプローラーでコピーした MAX／ZIP／MAXZIP／7Z／RAR をインポート", "Importa archivos MAX, ZIP, MAXZIP, 7Z o RAR copiados en el Explorador de Windows", "Importe des fichiers MAX, ZIP, MAXZIP, 7Z ou RAR copiés dans l’Explorateur Windows", "Importa arquivos MAX, ZIP, MAXZIP, 7Z ou RAR copiados no Explorador do Windows"),
    ("Import Archive", "匯入壓縮檔", "导入压缩包", "アーカイブをインポート", "Importar archivo", "Importer l’archive", "Importar arquivo"),
    ("Select All", "全選", "全选", "すべて選択", "Seleccionar todo", "Tout sélectionner", "Selecionar tudo"),
    ("Select None", "取消全選", "取消全选", "選択解除", "No seleccionar nada", "Ne rien sélectionner", "Selecionar nenhum"),
    ("Clear List", "清除清單", "清除列表", "リストをクリア", "Vaciar lista", "Vider la liste", "Limpar lista"),
    ("Clear MAX Archive List", "清除 MAX 壓縮檔清單", "清除 MAX 压缩包列表", "MAX アーカイブリストをクリア", "Vaciar lista de archivos MAX", "Vider la liste d’archives MAX", "Limpar lista de arquivos MAX"),
    ("Clear the pending list and safely release its temporary archive files", "清除待處理清單並安全釋放其暫存壓縮檔", "清除待处理列表并安全释放其临时压缩文件", "保留リストをクリアし、一時アーカイブを安全に解放", "Vacía la lista pendiente y libera de forma segura sus archivos temporales", "Vide la liste en attente et libère en toute sécurité ses fichiers d’archive temporaires", "Limpa a lista pendente e libera com segurança seus arquivos temporários"),
    ("Import Selected MAX Files", "匯入所選 MAX 檔", "导入所选 MAX 文件", "選択した MAX ファイルをインポート", "Importar archivos MAX seleccionados", "Importer les fichiers MAX sélectionnés", "Importar arquivos MAX selecionados"),
    ("Import the checked MAX files from the extracted ZIP cache", "從解壓的 ZIP 快取匯入勾選的 MAX 檔", "从解压的 ZIP 缓存导入勾选的 MAX 文件", "展開済み ZIP キャッシュからチェックした MAX をインポート", "Importa los archivos MAX marcados desde la caché ZIP extraída", "Importe les fichiers MAX cochés depuis le cache ZIP extrait", "Importa os arquivos MAX marcados a partir do cache ZIP extraído"),
    ("Set MAX Archive Selection", "設定 MAX 壓縮檔選取", "设置 MAX 压缩包选择", "MAX アーカイブの選択を設定", "Definir selección del archivo MAX", "Définir la sélection d’archive MAX", "Definir seleção do arquivo MAX"),
    ("Select or deselect all pending MAX files", "全選或取消全選待處理的 MAX 檔", "全选或取消全选待处理的 MAX 文件", "保留中の MAX ファイルをすべて選択／解除", "Selecciona o deselecciona todos los archivos MAX pendientes", "Sélectionne ou désélectionne tous les fichiers MAX en attente", "Seleciona ou desmarca todos os arquivos MAX pendentes"),
    ("Choose MAX Files", "選擇 MAX 檔案", "选择 MAX 文件", "MAX ファイルを選択", "Elegir archivos MAX", "Choisir les fichiers MAX", "Escolher arquivos MAX"),
    ("Choose which MAX files to import from the archive", "選擇要從壓縮檔匯入的 MAX 檔", "选择要从压缩包导入的 MAX 文件", "アーカイブからインポートする MAX ファイルを選択", "Elige qué archivos MAX importar del archivo", "Choisissez quels fichiers MAX importer depuis l’archive", "Escolha quais arquivos MAX importar do arquivo"),
    ("MAX Path", "MAX 路徑", "MAX 路径", "MAX パス", "Ruta MAX", "Chemin MAX", "Caminho MAX"),
    ("Extracted File", "已解壓檔案", "已解压文件", "展開済みファイル", "Archivo extraído", "Fichier extrait", "Arquivo extraído"),
    ("Source File", "來源檔案", "源文件", "ソースファイル", "Archivo de origen", "Fichier source", "Arquivo de origem"),
    ("Image Search Root", "影像搜尋根目錄", "图像搜索根目录", "画像検索ルート", "Raíz de búsqueda de imágenes", "Racine de recherche d’images", "Raiz de busca de imagens"),
    ("MAX Archive", "MAX 壓縮檔", "MAX 压缩包", "MAX アーカイブ", "Archivo MAX", "Archive MAX", "Arquivo MAX"),
    ("Show textures from all archives or one imported archive", "顯示所有壓縮檔或單一已匯入壓縮檔的貼圖", "显示所有压缩包或单个已导入压缩包的贴图", "すべてのアーカイブ、または 1 つのインポート済みアーカイブからテクスチャを表示", "Muestra texturas de todos los archivos o de un archivo importado", "Affiche les textures de toutes les archives ou d’une archive importée", "Mostra texturas de todos os arquivos ou de um arquivo importado"),
    ("Search Textures", "搜尋貼圖", "搜索贴图", "テクスチャを検索", "Buscar texturas", "Rechercher des textures", "Buscar texturas"),

    # --- Archive textures panel ---
    ("Archive Textures", "壓縮檔貼圖", "压缩包贴图", "アーカイブテクスチャ", "Texturas de archivo", "Textures d’archive", "Texturas de arquivo"),
    ("Max Asset Textures", "Max Asset 貼圖", "Max Asset 贴图", "Max Asset テクスチャ", "Texturas Max Asset", "Textures Max Asset", "Texturas Max Asset"),
    ("Open Browser", "開啟瀏覽器", "打开浏览器", "ブラウザーを開く", "Abrir navegador", "Ouvrir le navigateur", "Abrir navegador"),
    ("Open all images from imported MAX archives in a separate window", "在獨立視窗中開啟已匯入 MAX 壓縮檔的所有影像", "在独立窗口中打开已导入 MAX 压缩包的所有图像", "インポートした MAX アーカイブの全画像を別ウィンドウで開く", "Abre todas las imágenes de archivos MAX importados en una ventana aparte", "Ouvre toutes les images des archives MAX importées dans une fenêtre séparée", "Abre todas as imagens de arquivos MAX importados em uma janela separada"),
    ("Delete Unused Images", "刪除未使用影像", "删除未使用图像", "未使用の画像を削除", "Eliminar imágenes no usadas", "Supprimer les images inutilisées", "Excluir imagens não usadas"),
    ("Remove unused archive catalogue images from this Blender file", "從此 Blender 檔移除未使用的壓縮檔目錄影像", "从此 Blender 文件移除未使用的压缩包目录图像", "この Blender ファイルから未使用のアーカイブカタログ画像を削除", "Elimina del archivo de Blender las imágenes de catálogo de archivo no usadas", "Retire de ce fichier Blender les images de catalogue d’archive inutilisées", "Remove deste arquivo Blender as imagens de catálogo de arquivo não usadas"),
    ("Assign to Selected Image Texture", "指定至所選影像貼圖", "指定到所选图像纹理", "選択した Image Texture に割り当て", "Asignar a la Image Texture seleccionada", "Assigner à l’Image Texture sélectionnée", "Atribuir à Image Texture selecionada"),
    ("Assign Archive Texture", "指定壓縮檔貼圖", "指定压缩包贴图", "アーカイブテクスチャを割り当て", "Asignar textura de archivo", "Assigner une texture d’archive", "Atribuir textura de arquivo"),
    ("Assign the selected archive image to any Image Texture node", "將所選壓縮檔影像指定至任意 Image Texture 節點", "将所选压缩包图像指定到任意 Image Texture 节点", "選択したアーカイブ画像を任意の Image Texture ノードに割り当て", "Asigna la imagen de archivo seleccionada a cualquier nodo Image Texture", "Assigne l’image d’archive sélectionnée à n’importe quel nœud Image Texture", "Atribui a imagem de arquivo selecionada a qualquer nó Image Texture"),
    ("Show Texture in Explorer", "在檔案總管中顯示貼圖", "在资源管理器中显示贴图", "テクスチャをエクスプローラーで表示", "Mostrar textura en el Explorador", "Afficher la texture dans l’Explorateur", "Mostrar textura no Explorer"),
    ("Open Explorer with the selected archive image selected", "開啟檔案總管並選取所選壓縮檔影像", "打开资源管理器并选中所选压缩包图像", "エクスプローラーを開き、選択したアーカイブ画像を選択", "Abre el Explorador con la imagen de archivo seleccionada", "Ouvre l’Explorateur avec l’image d’archive sélectionnée", "Abre o Explorer com a imagem de arquivo selecionada"),
    ("Select Texture Archive", "選擇貼圖壓縮檔", "选择贴图压缩包", "テクスチャアーカイブを選択", "Seleccionar archivo de texturas", "Sélectionner l’archive de textures", "Selecionar arquivo de texturas"),

    # --- Background import ---
    ("Cancel Import", "取消匯入", "取消导入", "インポートをキャンセル", "Cancelar importación", "Annuler l’import", "Cancelar importação"),
    ("Copy Import Report", "複製匯入報告", "复制导入报告", "インポートレポートをコピー", "Copiar informe de importación", "Copier le rapport d’import", "Copiar relatório de importação"),
    ("No import report is available", "沒有可用的匯入報告", "没有可用的导入报告", "インポートレポートがありません", "No hay informe de importación", "Aucun rapport d’import disponible", "Nenhum relatório de importação disponível"),
    ("Import report copied to clipboard", "匯入報告已複製至剪貼簿", "导入报告已复制到剪贴板", "インポートレポートをコピーしました", "Informe de importación copiado", "Rapport d’import copié", "Relatório de importação copiado"),
    ("Cancel Background Import", "取消背景匯入", "取消后台导入", "バックグラウンドインポートをキャンセル", "Cancelar importación en segundo plano", "Annuler l’import en arrière-plan", "Cancelar importação em segundo plano"),
    ("Apply Background Import", "套用背景匯入", "应用后台导入", "バックグラウンドインポートを適用", "Aplicar importación en segundo plano", "Appliquer l’import en arrière-plan", "Aplicar importação em segundo plano"),
    ("Background State", "背景狀態", "后台状态", "バックグラウンド状態", "Estado en segundo plano", "État d’arrière-plan", "Estado em segundo plano"),
    ("Background Progress", "背景進度", "后台进度", "バックグラウンド進捗", "Progreso en segundo plano", "Progression en arrière-plan", "Progresso em segundo plano"),
    ("Background Message", "背景訊息", "后台消息", "バックグラウンドメッセージ", "Mensaje en segundo plano", "Message d’arrière-plan", "Mensagem em segundo plano"),
    ("Background Source", "背景來源", "后台来源", "バックグラウンドソース", "Origen en segundo plano", "Source d’arrière-plan", "Origem em segundo plano"),

    # --- Operator reports / feedback ---
    ("Choose an existing asset folder", "請選擇既有的資產資料夾", "请选择现有的资产文件夹", "既存のアセットフォルダーを選択してください", "Elija una carpeta de assets existente", "Choisissez un dossier d’assets existant", "Escolha uma pasta de assets existente"),
    ("Choose an existing texture folder", "請選擇既有的貼圖資料夾", "请选择现有的贴图文件夹", "既存のテクスチャフォルダーを選択してください", "Elija una carpeta de texturas existente", "Choisissez un dossier de textures existant", "Escolha uma pasta de texturas existente"),
    ("Add an asset path in Add-on Preferences", "請在附加元件偏好設定中新增資產路徑", "请在插件偏好设置中添加资产路径", "アドオン設定でアセットパスを追加してください", "Añada una ruta de asset en Preferencias del complemento", "Ajoutez un chemin d’asset dans les Préférences de l’add-on", "Adicione um caminho de asset nas Preferências do add-on"),
    ("The dropped MAX asset is unavailable", "放置的 MAX 資產無法使用", "放置的 MAX 资产不可用", "ドロップした MAX アセットは利用できません", "El asset MAX soltado no está disponible", "L’asset MAX déposé est indisponible", "O asset MAX solto não está disponível"),
    ("Could not import dropped asset", "無法匯入放置的資產", "无法导入放置的资产", "ドロップしたアセットをインポートできませんでした", "No se pudo importar el asset soltado", "Impossible d’importer l’asset déposé", "Não foi possível importar o asset solto"),
    ("Could not open the Max Asset Browser", "無法開啟 Max Asset 瀏覽器", "无法打开 Max Asset 浏览器", "Max Asset ブラウザーを開けませんでした", "No se pudo abrir el Navegador Max Asset", "Impossible d’ouvrir le Navigateur Max Asset", "Não foi possível abrir o Navegador Max Asset"),
    ("No missing MAX texture nodes were found", "找不到遺失的 MAX 貼圖節點", "未找到丢失的 MAX 贴图节点", "不足している MAX テクスチャノードは見つかりませんでした", "No se encontraron nodos de textura MAX faltantes", "Aucun nœud de texture MAX manquant trouvé", "Nenhum nó de textura MAX ausente foi encontrado"),
    ("No selected extracted MAX file is available", "沒有可用的已解壓且已選取的 MAX 檔", "没有可用的已解压且已选中的 MAX 文件", "選択された展開済み MAX ファイルがありません", "No hay ningún archivo MAX extraído y seleccionado disponible", "Aucun fichier MAX extrait et sélectionné n’est disponible", "Nenhum arquivo MAX extraído e selecionado está disponível"),
    ("No archive was selected", "未選取壓縮檔", "未选择压缩包", "アーカイブが選択されていません", "No se seleccionó ningún archivo", "Aucune archive n’a été sélectionnée", "Nenhum arquivo foi selecionado"),
    ("Using the existing extracted archive cache", "使用既有的解壓壓縮檔快取", "使用现有的解压压缩包缓存", "既存の展開済みアーカイブキャッシュを使用", "Usando la caché de archivo extraído existente", "Utilisation du cache d’archive extrait existant", "Usando o cache de arquivo extraído existente"),
    ("Choose an archive image and a shader node", "請選擇壓縮檔影像與著色器節點", "请选择压缩包图像与着色器节点", "アーカイブ画像とシェーダーノードを選択してください", "Elija una imagen de archivo y un nodo de sombreado", "Choisissez une image d’archive et un nœud de shader", "Escolha uma imagem de arquivo e um nó de shader"),
    ("Select an Image Texture node", "請選取 Image Texture 節點", "请选择 Image Texture 节点", "Image Texture ノードを選択してください", "Seleccione un nodo Image Texture", "Sélectionnez un nœud Image Texture", "Selecione um nó Image Texture"),
    ("Blender could not decode this archive image", "Blender 無法解碼此壓縮檔影像", "Blender 无法解码此压缩包图像", "Blender はこのアーカイブ画像をデコードできませんでした", "Blender no pudo decodificar esta imagen de archivo", "Blender n’a pas pu décoder cette image d’archive", "O Blender não pôde decodificar esta imagem de arquivo"),
    ("The extracted archive image is unavailable", "解壓後的壓縮檔影像無法使用", "解压后的压缩包图像不可用", "展開されたアーカイブ画像は利用できません", "La imagen de archivo extraída no está disponible", "L’image d’archive extraite est indisponible", "A imagem de arquivo extraída não está disponível"),
    ("Drop onto an Image Texture node", "請拖放到 Image Texture 節點上", "请拖放到 Image Texture 节点上", "Image Texture ノードにドロップしてください", "Suelte sobre un nodo Image Texture", "Déposez sur un nœud Image Texture", "Solte sobre um nó Image Texture"),
    ("Could not assign the dropped texture", "無法指定放置的貼圖", "无法指定放置的贴图", "ドロップしたテクスチャを割り当てできませんでした", "No se pudo asignar la textura soltada", "Impossible d’assigner la texture déposée", "Não foi possível atribuir a textura solta"),
    ("Max Asset Textures is already open", "Max Asset 貼圖已開啟", "Max Asset 贴图已打开", "Max Asset テクスチャは既に開いています", "Max Asset Textures ya está abierto", "Max Asset Textures est déjà ouvert", "Max Asset Textures já está aberto"),
    ("The texture browser window was not created", "未能建立貼圖瀏覽器視窗", "未能创建贴图浏览器窗口", "テクスチャブラウザーウィンドウが作成されませんでした", "No se creó la ventana del navegador de texturas", "La fenêtre du navigateur de textures n’a pas été créée", "A janela do navegador de texturas não foi criada"),
    ("The Image Editor texture browser was not created", "未能建立影像編輯器貼圖瀏覽器", "未能创建图像编辑器贴图浏览器", "画像エディターのテクスチャブラウザーが作成されませんでした", "No se creó el navegador de texturas del Editor de imágenes", "Le navigateur de textures de l’Éditeur d’images n’a pas été créé", "O navegador de texturas do Editor de Imagens não foi criado"),
    ("Queued %d MAX file(s) for background import", "已將 %d 個 MAX 檔排入背景匯入佇列", "已将 %d 个 MAX 文件排入后台导入队列", "%d 個の MAX ファイルをバックグラウンドインポートに待機", "%d archivo(s) MAX en cola para importación en segundo plano", "%d fichier(s) MAX mis en file pour l’import en arrière-plan", "%d arquivo(s) MAX enfileirado(s) para importação em segundo plano"),
    ("Background import started: %s", "已開始背景匯入：%s", "已开始后台导入：%s", "バックグラウンドインポートを開始：%s", "Importación en segundo plano iniciada: %s", "Import en arrière-plan démarré : %s", "Importação em segundo plano iniciada: %s"),
    ("Imported %d MAX file(s)", "已匯入 %d 個 MAX 檔", "已导入 %d 个 MAX 文件", "%d 個の MAX ファイルをインポートしました", "Se importaron %d archivo(s) MAX", "%d fichier(s) MAX importé(s)", "%d arquivo(s) MAX importado(s)"),
    ("MAX import failed: %s", "MAX 匯入失敗：%s", "MAX 导入失败：%s", "MAX のインポートに失敗：%s", "Falló la importación MAX: %s", "Échec de l’import MAX : %s", "Falha na importação MAX: %s"),
    ("Assigned %s", "已指定 %s", "已指定 %s", "%s を割り当てました", "Asignado %s", "Assigné %s", "Atribuído %s"),
    ("Could not assign texture: %s", "無法指定貼圖：%s", "无法指定贴图：%s", "テクスチャを割り当てできませんでした：%s", "No se pudo asignar la textura: %s", "Impossible d’assigner la texture : %s", "Não foi possível atribuir a textura: %s"),
    ("Could not open texture browser: %s", "無法開啟貼圖瀏覽器：%s", "无法打开贴图浏览器：%s", "テクスチャブラウザーを開けませんでした：%s", "No se pudo abrir el navegador de texturas: %s", "Impossible d’ouvrir le navigateur de textures : %s", "Não foi possível abrir o navegador de texturas: %s"),
    ("Background import could not start; temporary archive files were kept: %s", "無法開始背景匯入；已保留暫存壓縮檔：%s", "无法开始后台导入；已保留临时压缩文件：%s", "バックグラウンドインポートを開始できません。一時アーカイブを保持：%s", "No se pudo iniciar la importación en segundo plano; se conservaron archivos temporales: %s", "L’import en arrière-plan n’a pas pu démarrer ; fichiers d’archive temporaires conservés : %s", "Não foi possível iniciar a importação em segundo plano; arquivos temporários mantidos: %s"),
    ("Import ended, but temporary archive files were kept: %s", "匯入已結束，但已保留暫存壓縮檔：%s", "导入已结束，但已保留临时压缩文件：%s", "インポートは終了しましたが、一時アーカイブを保持：%s", "La importación terminó, pero se conservaron archivos temporales: %s", "L’import est terminé, mais des fichiers d’archive temporaires ont été conservés : %s", "A importação terminou, mas arquivos temporários foram mantidos: %s"),
    ("Import cancelled; temporary archive files were kept: %s", "已取消匯入；已保留暫存壓縮檔：%s", "已取消导入；已保留临时压缩文件：%s", "インポートをキャンセル。一時アーカイブを保持：%s", "Importación cancelada; se conservaron archivos temporales: %s", "Import annulé ; fichiers d’archive temporaires conservés : %s", "Importação cancelada; arquivos temporários mantidos: %s"),
    ("List cleared; temporary files were kept: %s", "清單已清除；已保留暫存檔：%s", "列表已清除；已保留临时文件：%s", "リストをクリア。一時ファイルを保持：%s", "Lista vaciada; se conservaron archivos temporales: %s", "Liste vidée ; fichiers temporaires conservés : %s", "Lista limpa; arquivos temporários mantidos: %s"),
    ("Max Asset libraries: %d added, %d synced, %d removed", "Max Asset 資產庫：新增 %d、同步 %d、移除 %d", "Max Asset 资产库：新增 %d、同步 %d、移除 %d", "Max Asset ライブラリ：追加 %d、同期 %d、削除 %d", "Bibliotecas Max Asset: %d añadidas, %d sincronizadas, %d eliminadas", "Bibliothèques Max Asset : %d ajoutée(s), %d synchronisée(s), %d supprimée(s)", "Bibliotecas Max Asset: %d adicionada(s), %d sincronizada(s), %d removida(s)"),
    ("World Environment", "世界環境", "世界环境", "ワールド環境", "Entorno del mundo", "Environnement du monde", "Ambiente do mundo"),
    ("Restore World Environment", "還原世界環境", "还原世界环境", "ワールド環境を復元", "Restaurar entorno del mundo", "Restaurer l’environnement du monde", "Restaurar ambiente do mundo"),
    ("Restore MAX World Environment", "還原 MAX 世界環境", "还原 MAX 世界环境", "MAX ワールド環境を復元", "Restaurar entorno MAX", "Restaurer l’environnement MAX", "Restaurar ambiente MAX"),
    ("Replace this Scene's World with the environment saved in the most recently imported MAX file", "以最近匯入的 MAX 檔案所儲存的環境取代此場景的 World", "使用最近导入的 MAX 文件中保存的环境替换此场景的 World", "このシーンのワールドを直近に読み込んだ MAX ファイルの環境で置き換えます", "Reemplaza el mundo de esta escena por el entorno guardado en el archivo MAX importado más recientemente", "Remplace le monde de cette scène par l’environnement enregistré dans le dernier fichier MAX importé", "Substitui o mundo desta cena pelo ambiente salvo no arquivo MAX importado mais recentemente"),
    ("This will replace the current Scene World.", "這將會取代目前場景的 World。", "这将替换当前场景的 World。", "現在のシーンワールドを置き換えます。", "Esto reemplazará el mundo actual de la escena.", "Cela remplacera le monde actuel de la scène.", "Isto substituirá o mundo atual da cena."),
    ("Imported MAX environment", "已匯入的 MAX 環境", "已导入的 MAX 环境", "読み込んだ MAX 環境", "Entorno MAX importado", "Environnement MAX importé", "Ambiente MAX importado"),
    ("Background and ambient colours", "背景與環境光顏色", "背景与环境光颜色", "背景色とアンビエントカラー", "Colores de fondo y ambiente", "Couleurs d’arrière-plan et ambiante", "Cores de fundo e ambiente"),
    ("Press OK to restore the environment.", "按「確定」以還原環境。", "按“确定”以还原环境。", "OK を押して環境を復元します。", "Pulse Aceptar para restaurar el entorno.", "Appuyez sur OK pour restaurer l’environnement.", "Pressione OK para restaurar o ambiente."),
    # --- Remaining Add-on Preferences, MAT and archive UI ---
    ("Keep an explicitly authored MAX Bitmap Input Gamma 2.2 in Cycles and Eevee shader graphs; when disabled, Blender uses its normal sRGB image decoding", "在 Cycles 與 Eevee 著色器節點中保留明確設定的 MAX Bitmap Input Gamma 2.2；停用時使用 Blender 的標準 sRGB 影像解碼", "在 Cycles 和 Eevee 着色器节点中保留明确设置的 MAX Bitmap Input Gamma 2.2；禁用时使用 Blender 的标准 sRGB 图像解码", "Cycles と Eevee のシェーダーグラフで明示指定された MAX Bitmap Input Gamma 2.2 を保持します。無効時は Blender 標準の sRGB 画像デコードを使用します", "Conserva el Gamma 2.2 de entrada definido explícitamente en MAX Bitmap dentro de los grafos de Cycles y Eevee; si se desactiva, Blender usa su decodificación sRGB normal", "Conserve le gamma d’entrée 2,2 explicitement défini dans MAX Bitmap pour les graphes Cycles et Eevee ; si désactivé, Blender utilise son décodage sRGB normal", "Mantém o Gamma 2.2 de entrada definido explicitamente no MAX Bitmap nos grafos do Cycles e Eevee; quando desativado, o Blender usa a decodificação sRGB normal"),
    ("Add Blender's native Smooth by Angle modifier to every imported mesh using this angle", "以此角度為每個匯入網格加入 Blender 原生的「依角度平滑」修改器", "以此角度为每个导入网格添加 Blender 原生的“按角度平滑”修改器", "この角度を使用して、インポートした各メッシュに Blender 標準の「角度でスムーズ」モディファイアーを追加します", "Añade el modificador nativo Suavizar por ángulo de Blender a cada malla importada usando este ángulo", "Ajoute le modificateur natif Lisser selon l’angle de Blender à chaque maillage importé avec cet angle", "Adiciona o modificador nativo Suavizar por Ângulo do Blender a cada malha importada usando este ângulo"),
    ("Smooth by Angle", "依角度平滑", "按角度平滑", "角度でスムーズ", "Suavizar por ángulo", "Lisser selon l’angle", "Suavizar por Ângulo"),
    ("Import 3DsMax Material Library (.mat)", "匯入 3DsMax 材質庫 (.mat)", "导入 3DsMax 材质库 (.mat)", "3DsMax マテリアルライブラリ (.mat) をインポート", "Importar biblioteca de materiales 3DsMax (.mat)", "Importer une bibliothèque de matériaux 3DsMax (.mat)", "Importar biblioteca de materiais 3DsMax (.mat)"),
    ("Import materials and texture graphs from a 3ds Max MAT library", "從 3ds Max MAT 材質庫匯入材質與貼圖節點圖", "从 3ds Max MAT 材质库导入材质和纹理节点图", "3ds Max MAT ライブラリからマテリアルとテクスチャグラフをインポートします", "Importa materiales y grafos de texturas desde una biblioteca MAT de 3ds Max", "Importe les matériaux et graphes de textures depuis une bibliothèque MAT 3ds Max", "Importa materiais e grafos de texturas de uma biblioteca MAT do 3ds Max"),
    ("Search for Textures", "搜尋貼圖", "搜索纹理", "テクスチャを検索", "Buscar texturas", "Rechercher les textures", "Procurar texturas"),
    ("Use 3ds Max Node Names", "使用 3ds Max 節點名稱", "使用 3ds Max 节点名称", "3ds Max のノード名を使用", "Usar nombres de nodos de 3ds Max", "Utiliser les noms de nœuds 3ds Max", "Usar nomes de nós do 3ds Max"),
    ("Always create a separate Blender material datablock", "一律建立獨立的 Blender 材質資料塊", "始终创建独立的 Blender 材质数据块", "常に別の Blender マテリアルデータブロックを作成します", "Crear siempre un bloque de datos de material de Blender independiente", "Toujours créer un bloc de données de matériau Blender distinct", "Sempre criar um bloco de dados de material separado no Blender"),
    ("Reuse a compatible material from the same MAT file and entry", "重用同一 MAT 檔案與項目中的相容材質", "复用同一 MAT 文件和条目中的兼容材质", "同じ MAT ファイルとエントリから互換性のあるマテリアルを再利用します", "Reutilizar un material compatible del mismo archivo y entrada MAT", "Réutiliser un matériau compatible issu du même fichier et de la même entrée MAT", "Reutilizar um material compatível do mesmo arquivo e entrada MAT"),
    ("Reuse the same MAT entry or create a separate material each time", "重用相同 MAT 項目，或每次建立獨立材質", "复用相同 MAT 条目，或每次创建独立材质", "同じ MAT エントリを再利用するか、毎回別のマテリアルを作成します", "Reutilizar la misma entrada MAT o crear un material independiente cada vez", "Réutiliser la même entrée MAT ou créer un matériau distinct à chaque fois", "Reutilizar a mesma entrada MAT ou criar um material separado a cada vez"),
    ("Assign the first library material to the target or active object", "將材質庫的第一個材質指定給目標或作用中物件", "将材质库中的第一个材质指定给目标或活动对象", "ライブラリの最初のマテリアルを対象またはアクティブオブジェクトに割り当てます", "Asignar el primer material de la biblioteca al objeto de destino o activo", "Assigner le premier matériau de la bibliothèque à l’objet cible ou actif", "Atribuir o primeiro material da biblioteca ao objeto de destino ou ativo"),
    ("Assign to Active Object", "指定給作用中物件", "指定给活动对象", "アクティブオブジェクトに割り当て", "Asignar al objeto activo", "Assigner à l’objet actif", "Atribuir ao objeto ativo"),
    ("Import only this entry from a multi-material MAT library", "只匯入多材質 MAT 材質庫中的此項目", "仅导入多材质 MAT 材质库中的此条目", "複数マテリアルの MAT ライブラリからこのエントリだけをインポートします", "Importar solo esta entrada de una biblioteca MAT con varios materiales", "Importer uniquement cette entrée d’une bibliothèque MAT multimatériau", "Importar apenas esta entrada de uma biblioteca MAT com vários materiais"),
    ("Material Index", "材質索引", "材质索引", "マテリアルインデックス", "Índice de material", "Index du matériau", "Índice do material"),
    ("No MAT library was selected", "未選取 MAT 材質庫", "未选择 MAT 材质库", "MAT ライブラリが選択されていません", "No se seleccionó ninguna biblioteca MAT", "Aucune bibliothèque MAT n’a été sélectionnée", "Nenhuma biblioteca MAT foi selecionada"),
    ("No supported materials found", "找不到支援的材質", "未找到支持的材质", "対応するマテリアルが見つかりません", "No se encontraron materiales compatibles", "Aucun matériau pris en charge trouvé", "Nenhum material compatível foi encontrado"),
    ("Imported %d material(s)", "已匯入 %d 個材質", "已导入 %d 个材质", "%d 個のマテリアルをインポートしました", "Se importaron %d material(es)", "%d matériau(x) importé(s)", "%d material(is) importado(s)"),
    (" and assigned the first material", "，並已指定第一個材質", "，并已指定第一个材质", "、最初のマテリアルを割り当てました", " y se asignó el primer material", " et le premier matériau a été assigné", " e o primeiro material foi atribuído"),
    ("3DsMax Material Library", "3DsMax 材質庫", "3DsMax 材质库", "3DsMax マテリアルライブラリ", "Biblioteca de materiales 3DsMax", "Bibliothèque de matériaux 3DsMax", "Biblioteca de materiais 3DsMax"),
    ("3DsMax Material Library (.mat)", "3DsMax 材質庫 (.mat)", "3DsMax 材质库 (.mat)", "3DsMax マテリアルライブラリ (.mat)", "Biblioteca de materiales 3DsMax (.mat)", "Bibliothèque de matériaux 3DsMax (.mat)", "Biblioteca de materiais 3DsMax (.mat)"),
    ("Cameras", "攝影機", "摄像机", "カメラ", "Cámaras", "Caméras", "Câmeras"),
    ("Keep an explicitly authored MAX Bitmap Input Gamma 2.2 in Cycles and Eevee; disable to use Blender's normal sRGB image decoding", "在 Cycles 與 Eevee 中保留明確設定的 MAX Bitmap Input Gamma 2.2；停用時使用 Blender 的標準 sRGB 影像解碼", "在 Cycles 和 Eevee 中保留明确设置的 MAX Bitmap Input Gamma 2.2；禁用时使用 Blender 的标准 sRGB 图像解码", "Cycles と Eevee で明示指定された MAX Bitmap Input Gamma 2.2 を保持します。無効時は Blender 標準の sRGB 画像デコードを使用します", "Conserva el Gamma 2.2 de entrada definido explícitamente en MAX Bitmap para Cycles y Eevee; desactívelo para usar la decodificación sRGB normal de Blender", "Conserve le gamma d’entrée 2,2 explicitement défini dans MAX Bitmap pour Cycles et Eevee ; désactivez-le pour utiliser le décodage sRGB normal de Blender", "Mantém o Gamma 2.2 de entrada definido explicitamente no MAX Bitmap no Cycles e Eevee; desative para usar a decodificação sRGB normal do Blender"),
    ("Choose whether importing the same MAT entry reuses its existing Blender material or creates another material datablock", "選擇再次匯入同一 MAT 項目時，重用現有 Blender 材質或建立另一個材質資料塊", "选择再次导入同一 MAT 条目时，是复用现有 Blender 材质还是创建另一个材质数据块", "同じ MAT エントリのインポート時に既存の Blender マテリアルを再利用するか、別のデータブロックを作成するかを選択します", "Elija si al importar la misma entrada MAT se reutiliza su material de Blender existente o se crea otro bloque de datos", "Choisissez si l’import de la même entrée MAT réutilise son matériau Blender existant ou crée un autre bloc de données", "Escolha se a importação da mesma entrada MAT reutiliza o material existente do Blender ou cria outro bloco de dados"),
    ("Reuse the material imported from the same MAT file and entry", "重用從同一 MAT 檔案及項目匯入的材質", "复用从同一 MAT 文件和条目导入的材质", "同じ MAT ファイルとエントリからインポートしたマテリアルを再利用します", "Reutilizar el material importado desde el mismo archivo y entrada MAT", "Réutiliser le matériau importé depuis le même fichier et la même entrée MAT", "Reutilizar o material importado do mesmo arquivo e entrada MAT"),
    ("Deprecated compatibility value; asset scans are unlimited", "已棄用的相容性數值；資產掃描不設上限", "已弃用的兼容性数值；资产扫描不设上限", "非推奨の互換値です。アセットスキャンに上限はありません", "Valor de compatibilidad obsoleto; los escaneos de assets son ilimitados", "Valeur de compatibilité obsolète ; les analyses d’assets sont illimitées", "Valor de compatibilidade obsoleto; as varreduras de assets são ilimitadas"),
    ("Legacy Maximum Assets", "舊版最大資產數量", "旧版最大资产数量", "旧最大アセット数", "Máximo de assets heredado", "Maximum d’assets hérité", "Máximo de assets legado"),
    ("Down", "向下", "向下", "下へ", "Abajo", "Vers le bas", "Para baixo"),
    ("Drop MAX Material", "放置 MAX 材質", "放置 MAX 材质", "MAX マテリアルをドロップ", "Soltar material MAX", "Déposer un matériau MAX", "Soltar material MAX"),
    ("Import and assign a MAX material to the drop target", "匯入 MAX 材質並指定給放置目標", "导入 MAX 材质并指定给放置目标", "MAX マテリアルをインポートしてドロップ先に割り当てます", "Importar y asignar un material MAX al destino donde se soltó", "Importer et assigner un matériau MAX à la cible du dépôt", "Importar e atribuir um material MAX ao destino da soltura"),
    ("Regenerate and persist Blender Material Preview images for every material asset", "為每個材質資產重新產生並儲存 Blender 材質預覽圖片", "为每个材质资产重新生成并保存 Blender 材质预览图", "すべてのマテリアルアセットの Blender プレビュー画像を再生成して保存します", "Regenerar y guardar las imágenes de vista previa de material de Blender para cada asset de material", "Régénérer et enregistrer les aperçus de matériau Blender pour chaque asset de matériau", "Regenerar e salvar as imagens de prévia de material do Blender para cada asset de material"),
    ("Regenerate the selected material asset preview", "重新產生所選材質資產的預覽", "重新生成所选材质资产的预览", "選択したマテリアルアセットのプレビューを再生成します", "Regenerar la vista previa del asset de material seleccionado", "Régénérer l’aperçu de l’asset de matériau sélectionné", "Regenerar a prévia do asset de material selecionado"),
    ("Delete the selected material's generated preview image", "刪除所選材質已產生的預覽圖片", "删除所选材质已生成的预览图", "選択したマテリアルの生成済みプレビュー画像を削除します", "Eliminar la imagen de vista previa generada del material seleccionado", "Supprimer l’image d’aperçu générée du matériau sélectionné", "Excluir a imagem de prévia gerada do material selecionado"),
    ("Delete every generated material preview image", "刪除所有已產生的材質預覽圖片", "删除所有已生成的材质预览图", "生成されたすべてのマテリアルプレビュー画像を削除します", "Eliminar todas las imágenes de vista previa de materiales generadas", "Supprimer toutes les images d’aperçu de matériau générées", "Excluir todas as imagens de prévia de material geradas"),
    ("Change Asset Page", "切換資產頁面", "切换资产页面", "アセットページを変更", "Cambiar página de assets", "Changer de page d’assets", "Alterar página de assets"),
    ("Show the previous or next bounded asset page", "顯示上一頁或下一頁資產", "显示上一页或下一页资产", "前または次のアセットページを表示します", "Mostrar la página de assets anterior o siguiente", "Afficher la page d’assets précédente ou suivante", "Mostrar a página de assets anterior ou seguinte"),
    ("Set MAX Asset Category", "設定 MAX 資產分類", "设置 MAX 资产分类", "MAX アセットカテゴリを設定", "Establecer categoría de assets MAX", "Définir la catégorie d’assets MAX", "Definir categoria de assets MAX"),
    ("Change MAX Asset Category Page", "切換 MAX 資產分類頁面", "切换 MAX 资产分类页面", "MAX アセットカテゴリページを変更", "Cambiar página de categorías de assets MAX", "Changer de page de catégories d’assets MAX", "Alterar página de categorias de assets MAX"),
    ("MAX Asset Category", "MAX 資產分類", "MAX 资产分类", "MAX アセットカテゴリ", "Categoría de assets MAX", "Catégorie d’assets MAX", "Categoria de assets MAX"),
    ("Asset Scan Status", "資產掃描狀態", "资产扫描状态", "アセットスキャン状態", "Estado del escaneo de assets", "État de l’analyse des assets", "Status da varredura de assets"),
    ("Material Preview Bake Status", "材質預覽烘焙狀態", "材质预览烘焙状态", "マテリアルプレビューのベイク状態", "Estado del horneado de vista previa de material", "État du calcul de l’aperçu du matériau", "Status da geração da prévia de material"),
    ("Category", "分類", "分类", "カテゴリ", "Categoría", "Catégorie", "Categoria"),
    ("Show assets from all or one subfolder category", "顯示全部資產或單一子資料夾分類中的資產", "显示全部资产或单个子文件夹分类中的资产", "すべてのアセット、または一つのサブフォルダカテゴリのアセットを表示します", "Mostrar assets de todas las categorías o de una sola subcarpeta", "Afficher les assets de toutes les catégories ou d’une seule sous-catégorie", "Mostrar assets de todas as categorias ou de uma única subpasta"),
    ("Imported MAX Models", "已匯入的 MAX 模型", "已导入的 MAX 模型", "インポート済み MAX モデル", "Modelos MAX importados", "Modèles MAX importés", "Modelos MAX importados"),
    ("Add Import with Blender (MaxAsset) for MAX and archive files without changing their default applications", "為 MAX 與壓縮檔加入「使用 Blender (MaxAsset) 匯入」，且不更改其預設應用程式", "为 MAX 和压缩文件添加“使用 Blender (MaxAsset) 导入”，且不更改其默认应用程序", "MAX およびアーカイブファイルに、既定のアプリを変更せず「Blender (MaxAsset) でインポート」を追加します", "Añadir Importar con Blender (MaxAsset) para archivos MAX y comprimidos sin cambiar sus aplicaciones predeterminadas", "Ajouter Importer avec Blender (MaxAsset) aux fichiers MAX et archives sans modifier leurs applications par défaut", "Adicionar Importar com Blender (MaxAsset) para arquivos MAX e compactados sem alterar os aplicativos padrão"),
    ("Remove the Windows Explorer entries created by MaxAsset", "移除 MaxAsset 建立的 Windows 檔案總管項目", "移除 MaxAsset 创建的 Windows 资源管理器项目", "MaxAsset が作成した Windows エクスプローラー項目を削除します", "Eliminar las entradas del Explorador de Windows creadas por MaxAsset", "Supprimer les entrées de l’Explorateur Windows créées par MaxAsset", "Remover as entradas do Explorador do Windows criadas pelo MaxAsset"),
    ("Could not import dropped MAX archive: %s", "無法匯入放置的 MAX 壓縮檔：%s", "无法导入放置的 MAX 压缩文件：%s", "ドロップした MAX アーカイブをインポートできませんでした：%s", "No se pudo importar el archivo MAX soltado: %s", "Impossible d’importer l’archive MAX déposée : %s", "Não foi possível importar o arquivo MAX solto: %s"),
    ("Extracting Archive", "正在解壓縮檔", "正在解压文件", "アーカイブを展開中", "Extrayendo archivo", "Extraction de l’archive", "Extraindo arquivo"),
    ("Asset Type", "資產類型", "资产类型", "アセットタイプ", "Tipo de asset", "Type d’asset", "Tipo de asset"),
    ("Target Object", "目標物件", "目标对象", "対象オブジェクト", "Objeto de destino", "Objet cible", "Objeto de destino"),
    ("Import Selected Assets", "匯入所選資產", "导入所选资产", "選択したアセットをインポート", "Importar assets seleccionados", "Importer les assets sélectionnés", "Importar assets selecionados"),
    ("Import the checked MAX scenes and material libraries from the archive", "從壓縮檔匯入已勾選的 MAX 場景與材質庫", "从压缩文件导入已勾选的 MAX 场景和材质库", "アーカイブからチェックした MAX シーンとマテリアルライブラリをインポートします", "Importar del archivo las escenas MAX y bibliotecas de materiales marcadas", "Importer depuis l’archive les scènes MAX et bibliothèques de matériaux cochées", "Importar do arquivo as cenas MAX e bibliotecas de materiais marcadas"),
    ("No selected extracted MAX or MAT file is available", "沒有可用且已選取的解壓 MAX 或 MAT 檔案", "没有可用且已选择的解压 MAX 或 MAT 文件", "選択された展開済み MAX または MAT ファイルがありません", "No hay ningún archivo MAX o MAT extraído y seleccionado disponible", "Aucun fichier MAX ou MAT extrait et sélectionné n’est disponible", "Nenhum arquivo MAX ou MAT extraído e selecionado está disponível"),
    ("Asset import failed: %s", "資產匯入失敗：%s", "资产导入失败：%s", "アセットのインポートに失敗：%s", "Falló la importación del asset: %s", "Échec de l’import de l’asset : %s", "Falha na importação do asset: %s"),
    ("Imported %d asset file(s)", "已匯入 %d 個資產檔案", "已导入 %d 个资产文件", "%d 個のアセットファイルをインポートしました", "Se importaron %d archivo(s) de asset", "%d fichier(s) d’asset importé(s)", "%d arquivo(s) de asset importado(s)"),
    ("Unsupported archive type: %s", "不支援的壓縮檔類型：%s", "不支持的压缩文件类型：%s", "対応していないアーカイブ形式：%s", "Tipo de archivo no compatible: %s", "Type d’archive non pris en charge : %s", "Tipo de arquivo não compatível: %s"),
    ("Finish MAX Archive Extraction", "完成 MAX 壓縮檔解壓", "完成 MAX 压缩文件解压", "MAX アーカイブの展開を完了", "Finalizar extracción del archivo MAX", "Terminer l’extraction de l’archive MAX", "Concluir extração do arquivo MAX"),
    ("Drop 3DsMax Archive", "放置 3DsMax 壓縮檔", "放置 3DsMax 压缩文件", "3DsMax アーカイブをドロップ", "Soltar archivo 3DsMax", "Déposer une archive 3DsMax", "Soltar arquivo 3DsMax"),
    ("Import ZIP, RAR, or 7Z archives dropped into Blender", "匯入拖放到 Blender 的 ZIP、RAR 或 7Z 壓縮檔", "导入拖放到 Blender 的 ZIP、RAR 或 7Z 压缩文件", "Blender にドロップした ZIP、RAR、7Z アーカイブをインポートします", "Importar archivos ZIP, RAR o 7Z soltados en Blender", "Importer les archives ZIP, RAR ou 7Z déposées dans Blender", "Importar arquivos ZIP, RAR ou 7Z soltos no Blender"),
    ("Import MAX, MAT, ZIP, MAXZIP, 7Z, or RAR files copied in the system file manager", "匯入從系統檔案管理員複製的 MAX、MAT、ZIP、MAXZIP、7Z 或 RAR 檔案", "导入从系统文件管理器复制的 MAX、MAT、ZIP、MAXZIP、7Z 或 RAR 文件", "システムのファイルマネージャーでコピーした MAX、MAT、ZIP、MAXZIP、7Z、RAR ファイルをインポートします", "Importar archivos MAX, MAT, ZIP, MAXZIP, 7Z o RAR copiados en el administrador de archivos del sistema", "Importer les fichiers MAX, MAT, ZIP, MAXZIP, 7Z ou RAR copiés dans le gestionnaire de fichiers du système", "Importar arquivos MAX, MAT, ZIP, MAXZIP, 7Z ou RAR copiados no gerenciador de arquivos do sistema"),
    ("Choose MAX Assets", "選擇 MAX 資產", "选择 MAX 资产", "MAX アセットを選択", "Elegir assets MAX", "Choisir les assets MAX", "Escolher assets MAX"),
    ("Choose which MAX scenes or materials to import", "選擇要匯入的 MAX 場景或材質", "选择要导入的 MAX 场景或材质", "インポートする MAX シーンまたはマテリアルを選択します", "Elegir qué escenas o materiales MAX importar", "Choisir les scènes ou matériaux MAX à importer", "Escolher quais cenas ou materiais MAX importar"),
    ("Restored MAX world environment: %s", "已還原 MAX 世界環境：%s", "已还原 MAX 世界环境：%s", "MAX ワールド環境を復元しました: %s", "Entorno MAX restaurado: %s", "Environnement MAX restauré : %s", "Ambiente MAX restaurado: %s"),
    (" with %d warning(s)", "，有 %d 個警告", "，有 %d 个警告", "、%d 件の警告あり", " con %d advertencia(s)", " avec %d avertissement(s)", " com %d aviso(s)"),
    (" · %d from cache", " · %d 個來自快取", " · %d 个来自缓存", " · %d 件はキャッシュから取得", " · %d desde la caché", " · %d depuis le cache", " · %d do cache"),
    ("%d archive(s) · %d asset file(s)", "%d 個壓縮檔 · %d 個資產檔案", "%d 个压缩文件 · %d 个资产文件", "%d 個のアーカイブ · %d 個のアセットファイル", "%d archivo(s) · %d archivo(s) de asset", "%d archive(s) · %d fichier(s) d’asset", "%d arquivo(s) · %d arquivo(s) de asset"),
    ("%s preferences are unavailable", "無法使用 %s 偏好設定", "无法使用 %s 偏好设置", "%s のプリファレンスを使用できません", "Las preferencias de %s no están disponibles", "Les préférences de %s ne sont pas disponibles", "As preferências do %s não estão disponíveis"),
    ("A background MAX import is already running", "已有 MAX 背景匯入正在執行", "已有 MAX 后台导入正在运行", "MAX のバックグラウンドインポートは既に実行中です", "Ya se está ejecutando una importación MAX en segundo plano", "Un import MAX en arrière-plan est déjà en cours", "Uma importação MAX em segundo plano já está em execução"),
    ("Adding imported objects to the current file", "正在將匯入物件加入目前檔案", "正在将导入对象添加到当前文件", "インポートしたオブジェクトを現在のファイルに追加中", "Añadiendo los objetos importados al archivo actual", "Ajout des objets importés au fichier actuel", "Adicionando os objetos importados ao arquivo atual"),
    ("Another MAX archive is already being extracted", "另一個 MAX 壓縮檔正在解壓", "另一个 MAX 压缩文件正在解压", "別の MAX アーカイブを展開中です", "Ya se está extrayendo otro archivo MAX", "Une autre archive MAX est déjà en cours d’extraction", "Outro arquivo MAX já está sendo extraído"),
    ("Background batch: %d finished, %d partial, %d failed, %d cancelled", "背景批次：%d 個完成，%d 個部分完成，%d 個失敗，%d 個已取消", "后台批次：%d 个完成，%d 个部分完成，%d 个失败，%d 个已取消", "バックグラウンドバッチ：完了 %d、部分完了 %d、失敗 %d、キャンセル %d", "Lote en segundo plano: %d finalizado(s), %d parcial(es), %d fallido(s), %d cancelado(s)", "Lot en arrière-plan : %d terminé(s), %d partiel(s), %d échoué(s), %d annulé(s)", "Lote em segundo plano: %d concluído(s), %d parcial(is), %d com falha, %d cancelado(s)"),
    ("Background import", "背景匯入", "后台导入", "バックグラウンドインポート", "Importación en segundo plano", "Import en arrière-plan", "Importação em segundo plano"),
    ("Background import failed", "背景匯入失敗", "后台导入失败", "バックグラウンドインポートに失敗しました", "Falló la importación en segundo plano", "Échec de l’import en arrière-plan", "Falha na importação em segundo plano"),
    ("Background result was incomplete after Blender exited", "Blender 結束後的背景結果不完整", "Blender 退出后的后台结果不完整", "Blender 終了後のバックグラウンド結果が不完全です", "El resultado en segundo plano quedó incompleto tras cerrarse Blender", "Le résultat en arrière-plan était incomplet après la fermeture de Blender", "O resultado em segundo plano ficou incompleto após o Blender encerrar"),
    ("Cancelling background import", "正在取消背景匯入", "正在取消后台导入", "バックグラウンドインポートをキャンセル中", "Cancelando la importación en segundo plano", "Annulation de l’import en arrière-plan", "Cancelando a importação em segundo plano"),
    ("Choose a ZIP, RAR, or 7Z MAX archive", "請選擇 ZIP、RAR 或 7Z MAX 壓縮檔", "请选择 ZIP、RAR 或 7Z MAX 压缩文件", "ZIP、RAR、または 7Z の MAX アーカイブを選択してください", "Elija un archivo MAX ZIP, RAR o 7Z", "Choisissez une archive MAX ZIP, RAR ou 7Z", "Escolha um arquivo MAX ZIP, RAR ou 7Z"),
    ("Clipboard contains no .max, .mat, .zip, .maxzip, .7z, or .rar files", "剪貼簿沒有 .max、.mat、.zip、.maxzip、.7z 或 .rar 檔案", "剪贴板中没有 .max、.mat、.zip、.maxzip、.7z 或 .rar 文件", "クリップボードに .max、.mat、.zip、.maxzip、.7z、.rar ファイルがありません", "El portapapeles no contiene archivos .max, .mat, .zip, .maxzip, .7z ni .rar", "Le presse-papiers ne contient aucun fichier .max, .mat, .zip, .maxzip, .7z ou .rar", "A área de transferência não contém arquivos .max, .mat, .zip, .maxzip, .7z ou .rar"),
    ("Clipboard contains no existing copied file paths", "剪貼簿沒有已複製且存在的檔案路徑", "剪贴板中没有已复制且存在的文件路径", "クリップボードにコピー済みの有効なファイルパスがありません", "El portapapeles no contiene rutas copiadas de archivos existentes", "Le presse-papiers ne contient aucun chemin copié vers un fichier existant", "A área de transferência não contém caminhos copiados de arquivos existentes"),
    ("Clipboard · %d source(s) · %d asset file(s)", "剪貼簿 · %d 個來源 · %d 個資產檔案", "剪贴板 · %d 个来源 · %d 个资产文件", "クリップボード · %d 個のソース · %d 個のアセットファイル", "Portapapeles · %d fuente(s) · %d archivo(s) de asset", "Presse-papiers · %d source(s) · %d fichier(s) d’asset", "Área de transferência · %d fonte(s) · %d arquivo(s) de asset"),
    ("Could not add background result: %s", "無法加入背景結果：%s", "无法添加后台结果：%s", "バックグラウンド結果を追加できませんでした：%s", "No se pudo añadir el resultado en segundo plano: %s", "Impossible d’ajouter le résultat en arrière-plan : %s", "Não foi possível adicionar o resultado em segundo plano: %s"),
    ("Could not open %s preferences", "無法開啟 %s 偏好設定", "无法打开 %s 偏好设置", "%s のプリファレンスを開けませんでした", "No se pudieron abrir las preferencias de %s", "Impossible d’ouvrir les préférences de %s", "Não foi possível abrir as preferências do %s"),
    ("Could not start archive extraction: %s", "無法開始解壓縮檔：%s", "无法开始解压文件：%s", "アーカイブの展開を開始できませんでした：%s", "No se pudo iniciar la extracción del archivo: %s", "Impossible de démarrer l’extraction de l’archive : %s", "Não foi possível iniciar a extração do arquivo: %s"),
    ("Could not start queued background import: %s", "無法啟動已排程的背景匯入：%s", "无法启动已排队的后台导入：%s", "キュー内のバックグラウンドインポートを開始できませんでした：%s", "No se pudo iniciar la importación en segundo plano en cola: %s", "Impossible de démarrer l’import en arrière-plan en attente : %s", "Não foi possível iniciar a importação em segundo plano na fila: %s"),
    ("Deleted %d unused image(s); retained %d used image(s)", "已刪除 %d 個未使用圖片；保留 %d 個使用中圖片", "已删除 %d 个未使用图像；保留 %d 个使用中图像", "未使用の画像を %d 個削除し、使用中の画像を %d 個保持しました", "Se eliminaron %d imagen(es) sin usar; se conservaron %d en uso", "%d image(s) inutilisée(s) supprimée(s) ; %d image(s) utilisée(s) conservée(s)", "%d imagem(ns) não usada(s) excluída(s); %d imagem(ns) em uso mantida(s)"),
    ("Drop the asset inside a 3D Viewport", "請將資產放置在 3D 視圖內", "请将资产放置在 3D 视图内", "アセットを 3D ビューポート内にドロップしてください", "Suelte el asset dentro de una Vista 3D", "Déposez l’asset dans une Vue 3D", "Solte o asset dentro de uma Vista 3D"),
    ("Extracting %d MAX archive(s) in the background", "正在背景解壓 %d 個 MAX 壓縮檔", "正在后台解压 %d 个 MAX 压缩文件", "%d 個の MAX アーカイブをバックグラウンドで展開中", "Extrayendo %d archivo(s) MAX en segundo plano", "Extraction de %d archive(s) MAX en arrière-plan", "Extraindo %d arquivo(s) MAX em segundo plano"),
    ("Failed: %s", "失敗：%s", "失败：%s", "失敗：%s", "Falló: %s", "Échec : %s", "Falha: %s"),
    ("Found %d MAX/MAT asset file(s) from the clipboard. Choose files in %s.", "從剪貼簿找到 %d 個 MAX/MAT 資產檔案。請在%s選擇檔案。", "从剪贴板找到 %d 个 MAX/MAT 资产文件。请在%s选择文件。", "クリップボードから %d 個の MAX/MAT アセットファイルが見つかりました。%sでファイルを選択してください。", "Se encontraron %d archivo(s) de asset MAX/MAT en el portapapeles. Elija los archivos en %s.", "%d fichier(s) d’asset MAX/MAT trouvé(s) dans le presse-papiers. Choisissez les fichiers dans %s.", "%d arquivo(s) de asset MAX/MAT encontrado(s) na área de transferência. Escolha os arquivos em %s."),
    ("Found %d MAX/MAT asset file(s). Choose files in %s.", "找到 %d 個 MAX/MAT 資產檔案。請在%s選擇檔案。", "找到 %d 个 MAX/MAT 资产文件。请在%s选择文件。", "%d 個の MAX/MAT アセットファイルが見つかりました。%sでファイルを選択してください。", "Se encontraron %d archivo(s) de asset MAX/MAT. Elija los archivos en %s.", "%d fichier(s) d’asset MAX/MAT trouvé(s). Choisissez les fichiers dans %s.", "%d arquivo(s) de asset MAX/MAT encontrado(s). Escolha os arquivos em %s."),
    ("Ignored %d item(s).", "已忽略 %d 個項目。", "已忽略 %d 个项目。", "%d 件を無視しました。", "Se ignoraron %d elemento(s).", "%d élément(s) ignoré(s).", "%d item(ns) ignorado(s)."),
    ("Ignored %d unsupported item(s)", "已忽略 %d 個不支援項目", "已忽略 %d 个不支持的项目", "対応していない %d 件を無視しました", "Se ignoraron %d elemento(s) no compatible(s)", "%d élément(s) non pris en charge ignoré(s)", "%d item(ns) não compatível(is) ignorado(s)"),
    ("Imported %d material library item(s)", "已匯入 %d 個材質庫項目", "已导入 %d 个材质库项目", "%d 件のマテリアルライブラリ項目をインポートしました", "Se importaron %d elemento(s) de biblioteca de materiales", "%d élément(s) de bibliothèque de matériaux importé(s)", "%d item(ns) da biblioteca de materiais importado(s)"),
    ("Imported %d material library item(s); failed: %s", "已匯入 %d 個材質庫項目；失敗：%s", "已导入 %d 个材质库项目；失败：%s", "%d 件のマテリアルライブラリ項目をインポートしました。失敗：%s", "Se importaron %d elemento(s) de biblioteca de materiales; falló: %s", "%d élément(s) de bibliothèque de matériaux importé(s) ; échec : %s", "%d item(ns) da biblioteca de materiais importado(s); falha: %s"),
    ("Imported %d object(s) from persistent cache", "已從永久快取匯入 %d 個物件", "已从持久缓存导入 %d 个对象", "永続キャッシュから %d 個のオブジェクトをインポートしました", "Se importaron %d objeto(s) desde la caché persistente", "%d objet(s) importé(s) depuis le cache persistant", "%d objeto(s) importado(s) do cache persistente"),
    ("Imported %d object(s) in background", "已在背景匯入 %d 個物件", "已在后台导入 %d 个对象", "%d 個のオブジェクトをバックグラウンドでインポートしました", "Se importaron %d objeto(s) en segundo plano", "%d objet(s) importé(s) en arrière-plan", "%d objeto(s) importado(s) em segundo plano"),
    ("Imported %d; failed: %s", "已匯入 %d 個；失敗：%s", "已导入 %d 个；失败：%s", "%d 件をインポートしました。失敗：%s", "Se importaron %d; falló: %s", "%d importé(s) ; échec : %s", "%d importado(s); falha: %s"),
    ("Material archives are ready without MAX conversion", "材質壓縮檔已就緒，無需 MAX 轉換", "材质压缩文件已就绪，无需 MAX 转换", "マテリアルアーカイブは MAX 変換なしで使用できます", "Los archivos de materiales están listos sin conversión MAX", "Les archives de matériaux sont prêtes sans conversion MAX", "Os arquivos de materiais estão prontos sem conversão MAX"),
    ("No MAX or MAT files were found", "找不到 MAX 或 MAT 檔案", "未找到 MAX 或 MAT 文件", "MAX または MAT ファイルが見つかりません", "No se encontraron archivos MAX ni MAT", "Aucun fichier MAX ou MAT trouvé", "Nenhum arquivo MAX ou MAT foi encontrado"),
    ("Persistent cache: %d ready, %d partial, %d failed, %d cancelled", "永久快取：%d 個就緒，%d 個部分完成，%d 個失敗，%d 個已取消", "持久缓存：%d 个就绪，%d 个部分完成，%d 个失败，%d 个已取消", "永続キャッシュ：準備完了 %d、部分完了 %d、失敗 %d、キャンセル %d", "Caché persistente: %d listo(s), %d parcial(es), %d fallido(s), %d cancelado(s)", "Cache persistant : %d prêt(s), %d partiel(s), %d échoué(s), %d annulé(s)", "Cache persistente: %d pronto(s), %d parcial(is), %d com falha, %d cancelado(s)"),
    ("Prepared cached asset: %s", "已準備快取資產：%s", "已准备缓存资产：%s", "キャッシュ済みアセットを準備しました：%s", "Asset en caché preparado: %s", "Asset en cache préparé : %s", "Asset em cache preparado: %s"),
    ("Preparing %d persistent MAX cache item(s) in background", "正在背景準備 %d 個永久 MAX 快取項目", "正在后台准备 %d 个持久 MAX 缓存项目", "%d 件の永続 MAX キャッシュ項目をバックグラウンドで準備中", "Preparando %d elemento(s) de caché MAX persistente en segundo plano", "Préparation de %d élément(s) du cache MAX persistant en arrière-plan", "Preparando %d item(ns) do cache MAX persistente em segundo plano"),
    ("Queued %s", "已排程 %s", "已排队 %s", "%s をキューに追加しました", "%s añadido a la cola", "%s ajouté à la file d’attente", "%s adicionado à fila"),
    ("Queued background import cancelled", "已取消排程中的背景匯入", "已取消排队的后台导入", "キュー内のバックグラウンドインポートをキャンセルしました", "Se canceló la importación en segundo plano en cola", "L’import en arrière-plan en attente a été annulé", "A importação em segundo plano na fila foi cancelada"),
    ("Queued background imports cancelled", "已取消排程中的背景匯入", "已取消排队的后台导入", "キュー内のバックグラウンドインポートをキャンセルしました", "Se cancelaron las importaciones en segundo plano en cola", "Les imports en arrière-plan en attente ont été annulés", "As importações em segundo plano na fila foram canceladas"),
    ("Relinked %d missing texture(s)", "已重新連結 %d 個遺失貼圖", "已重新链接 %d 个丢失贴图", "%d 個の不足テクスチャを再リンクしました", "Se volvieron a vincular %d textura(s) faltante(s)", "%d texture(s) manquante(s) reconnectée(s)", "%d textura(s) ausente(s) revinculada(s)"),
    ("Relinked %d; %d texture(s) remain missing", "已重新連結 %d 個；仍有 %d 個貼圖遺失", "已重新链接 %d 个；仍有 %d 个贴图丢失", "%d 個を再リンクしました。%d 個のテクスチャがまだ不足しています", "Se volvieron a vincular %d; aún faltan %d textura(s)", "%d reconnectée(s) ; %d texture(s) restent manquante(s)", "%d revinculada(s); %d textura(s) continuam ausentes"),
    ("Temporary archive cleanup failed: %s", "清理暫存壓縮檔失敗：%s", "清理临时压缩文件失败：%s", "一時アーカイブのクリーンアップに失敗しました：%s", "Falló la limpieza del archivo temporal: %s", "Échec du nettoyage de l’archive temporaire : %s", "Falha ao limpar o arquivo temporário: %s"),
    ("Temporary archive files were kept: %s", "已保留暫存壓縮檔：%s", "已保留临时压缩文件：%s", "一時アーカイブファイルを保持しました：%s", "Se conservaron los archivos temporales: %s", "Les fichiers d’archive temporaires ont été conservés : %s", "Os arquivos temporários foram mantidos: %s"),
    ("Temporary files were kept: %s", "已保留暫存檔：%s", "已保留临时文件：%s", "一時ファイルを保持しました：%s", "Se conservaron los archivos temporales: %s", "Les fichiers temporaires ont été conservés : %s", "Os arquivos temporários foram mantidos: %s"),
    ("Windows MaxAsset right-click menu installed", "已安裝 Windows MaxAsset 右鍵選單", "已安装 Windows MaxAsset 右键菜单", "Windows の MaxAsset 右クリックメニューをインストールしました", "Se instaló el menú contextual de MaxAsset en Windows", "Le menu contextuel MaxAsset de Windows a été installé", "O menu de contexto do MaxAsset no Windows foi instalado"),
    ("Windows MaxAsset right-click menu removed", "已移除 Windows MaxAsset 右鍵選單", "已移除 Windows MaxAsset 右键菜单", "Windows の MaxAsset 右クリックメニューを削除しました", "Se eliminó el menú contextual de MaxAsset en Windows", "Le menu contextuel MaxAsset de Windows a été supprimé", "O menu de contexto do MaxAsset no Windows foi removido"),
    ("and %d more", "以及另外 %d 個", "以及另外 %d 个", "ほか %d 件", "y %d más", "et %d de plus", "e mais %d"),
    ("the 3D Viewport N-panel > Max Asset tab", "「3D 視圖 N 面板 > Max Asset」分頁", "“3D 视图 N 面板 > Max Asset”选项卡", "3D ビューポートの N パネル > Max Asset タブ", "la pestaña Vista 3D > panel N > Max Asset", "l’onglet Vue 3D > panneau N > Max Asset", "a aba Vista 3D > painel N > Max Asset"),
    ("the MAX file selection popup", "MAX 檔案選擇彈出視窗", "MAX 文件选择弹窗", "MAX ファイル選択ポップアップ", "la ventana emergente de selección de archivos MAX", "la fenêtre de sélection des fichiers MAX", "a janela de seleção de arquivos MAX"),
    ("Positive X axis", "正 X 軸", "正 X 轴", "正の X 軸", "Eje X positivo", "Axe X positif", "Eixo X positivo"),
    ("Positive Y axis", "正 Y 軸", "正 Y 轴", "正の Y 軸", "Eje Y positivo", "Axe Y positif", "Eixo Y positivo"),
    ("Positive Z axis", "正 Z 軸", "正 Z 轴", "正の Z 軸", "Eje Z positivo", "Axe Z positif", "Eixo Z positivo"),
    ("Negative X axis", "負 X 軸", "负 X 轴", "負の X 軸", "Eje X negativo", "Axe X négatif", "Eixo X negativo"),
    ("Negative Y axis", "負 Y 軸", "负 Y 轴", "負の Y 軸", "Eje Y negativo", "Axe Y négatif", "Eixo Y negativo"),
    ("Negative Z axis", "負 Z 軸", "负 Z 轴", "負の Z 軸", "Eje Z negativo", "Axe Z négatif", "Eixo Z negativo"),
)


_LOCALE_INDEX = {
    "zh_HANT": 1,
    "zh_HANS": 2,
    "ja_JP": 3,
    "es": 4,
    "fr_FR": 5,
    "pt_BR": 6,
    "pt_PT": 6,  # European Portuguese shares Brazilian strings for now
}


def _build_translations_dict() -> dict[str, dict[tuple[str, str], str]]:
    """Build the dict expected by ``bpy.app.translations.register``."""

    result: dict[str, dict[tuple[str, str], str]] = {
        locale: {} for locale in SUPPORTED_LOCALES
    }
    for row in _CATALOG:
        msgid = row[0]
        for locale, index in _LOCALE_INDEX.items():
            msgstr = row[index]
            if msgstr and msgstr != msgid:
                # Default context for UI / RNA strings.
                result[locale][("*", msgid)] = msgstr
    # Drop empty locale tables (should not happen with our catalog).
    return {locale: table for locale, table in result.items() if table}


_translations_dict: dict[str, dict[tuple[str, str], str]] | None = None
_registered = False


def get_translations_dict() -> Mapping[str, Mapping[tuple[str, str], str]]:
    global _translations_dict
    if _translations_dict is None:
        _translations_dict = _build_translations_dict()
    return _translations_dict


def register() -> None:
    """Register translations with Blender (safe to call more than once)."""

    global _registered
    if _registered:
        return
    try:
        bpy.app.translations.register(_TRANSLATION_MODULE, get_translations_dict())
        _registered = True
    except ValueError:
        # Already registered under this module name (e.g. after reload).
        try:
            bpy.app.translations.unregister(_TRANSLATION_MODULE)
        except Exception:
            pass
        bpy.app.translations.register(_TRANSLATION_MODULE, get_translations_dict())
        _registered = True


def unregister() -> None:
    """Unregister translations."""

    global _registered
    if not _registered:
        return
    try:
        bpy.app.translations.unregister(_TRANSLATION_MODULE)
    except Exception:
        pass
    _registered = False


__all__ = [
    "SUPPORTED_LOCALES",
    "_",
    "detect_language",
    "get_translations_dict",
    "is_supported_locale",
    "normalize_locale",
    "resolve_ui_language",
    "translate_ui",
    "pgettext",
    "register",
    "tip_",
    "unregister",
]
