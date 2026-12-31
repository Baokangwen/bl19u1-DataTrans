from __future__ import annotations

import io
from pathlib import Path
from typing import List, Optional, Tuple

from docx import Document
from PIL import Image as PILImage
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Inches, Pt, RGBColor

PROJECT_ROOT = Path(__file__).resolve().parent.parent
IMG_DIR = PROJECT_ROOT / "docs" / "manual_images"
OUTPUT_DOCX = PROJECT_ROOT / "docs" / "BL19U1_MX_DataTrans_操作手册.docx"

# 配色体系（与系统科研深蓝风格一致）
NAVY = RGBColor(0x0F, 0x29, 0x42)
PRIMARY = RGBColor(0x0F, 0x4C, 0x81)
ACCENT = RGBColor(0x02, 0x84, 0xC7)
TEXT_DARK = RGBColor(0x1E, 0x29, 0x3B)
TEXT_MUTED = RGBColor(0x64, 0x74, 0x8B)
WARN_TEXT = RGBColor(0x92, 0x40, 0x0E)


def set_cell_shading(cell, hex_color: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{hex_color}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def set_cell_margins(cell, top=100, bottom=100, left=140, right=140) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def set_table_borders(table, color="CBD5E1", sz="4") -> None:
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:bottom w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:left w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:right w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:insideH w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:insideV w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f"</w:tblBorders>"
    )
    tblPr.append(borders)


def apply_run_font(run, name="微软雅黑", size_pt: float = 10.5, bold: bool = False, color: Optional[RGBColor] = None) -> None:
    run.font.name = name
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
    run.font.size = Pt(size_pt)
    run.bold = bold
    if color is not None:
        run.font.color.rgb = color


def add_heading_1(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(16)
    p.paragraph_format.space_after = Pt(8)
    p.paragraph_format.keep_with_next = True
    # 底部蓝色分割线
    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="10" w:space="4" w:color="0F4C81"/></w:pBdr>'
    )
    p._p.get_or_add_pPr().append(pBdr)
    r = p.add_run(text)
    apply_run_font(r, size_pt=15, bold=True, color=NAVY)


def add_heading_2(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(12)
    p.paragraph_format.space_after = Pt(5)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    apply_run_font(r, size_pt=12, bold=True, color=PRIMARY)


def add_body(doc: Document, text: str, bold_prefix: Optional[str] = None, space_after: float = 5) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.3
    if bold_prefix:
        rb = p.add_run(bold_prefix)
        apply_run_font(rb, size_pt=10.5, bold=True, color=TEXT_DARK)
    r = p.add_run(text)
    apply_run_font(r, size_pt=10.5, bold=False, color=TEXT_DARK)


def add_bullet(doc: Document, bold_prefix: str, text: str) -> None:
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.line_spacing = 1.28
    if bold_prefix:
        rb = p.add_run(bold_prefix)
        apply_run_font(rb, size_pt=10.5, bold=True, color=TEXT_DARK)
    r = p.add_run(text)
    apply_run_font(r, size_pt=10.5, color=TEXT_DARK)


def add_callout(doc: Document, title: str, content: str, kind: str = "info") -> None:
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    tbl.columns[0].width = Cm(16.0)
    cell = tbl.cell(0, 0)
    cell.width = Cm(16.0)
    bg = "FEF3C7" if kind == "warn" else "EFF6FF"
    border_hex = "D97706" if kind == "warn" else "0284C7"
    title_color = WARN_TEXT if kind == "warn" else PRIMARY
    set_cell_shading(cell, bg)
    set_cell_margins(cell, top=120, bottom=120, left=180, right=160)

    tcPr = cell._tc.get_or_add_tcPr()
    borders = parse_xml(
        f'<w:tcBorders {nsdecls("w")}>'
        f'<w:left w:val="single" w:sz="24" w:space="0" w:color="{border_hex}"/>'
        f'<w:top w:val="none"/><w:right w:val="none"/><w:bottom w:val="none"/>'
        f"</w:tcBorders>"
    )
    tcPr.append(borders)

    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(3)
    rt = p.add_run(title)
    apply_run_font(rt, size_pt=10.5, bold=True, color=title_color)

    p2 = cell.add_paragraph()
    p2.paragraph_format.space_after = Pt(0)
    p2.paragraph_format.line_spacing = 1.28
    rc = p2.add_run(content)
    apply_run_font(rc, size_pt=10, color=TEXT_DARK)

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_after = Pt(4)


def add_styled_table(doc: Document, headers: List[str], rows: List[Tuple[str, ...]], col_widths_cm: List[float]) -> None:
    tbl = doc.add_table(rows=len(rows) + 1, cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    set_table_borders(tbl, color="CBD5E1", sz="4")

    for j, h in enumerate(headers):
        cell = tbl.cell(0, j)
        cell.width = Cm(col_widths_cm[j])
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        set_cell_shading(cell, "0F2942")
        set_cell_margins(cell, top=110, bottom=110, left=120, right=120)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(h)
        apply_run_font(r, size_pt=10, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

    for i, row_vals in enumerate(rows):
        bg = "F8FAFC" if i % 2 == 1 else "FFFFFF"
        for j, val in enumerate(row_vals):
            cell = tbl.cell(i + 1, j)
            cell.width = Cm(col_widths_cm[j])
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            set_cell_shading(cell, bg)
            set_cell_margins(cell, top=95, bottom=95, left=120, right=120)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.25
            r = p.add_run(val)
            apply_run_font(r, size_pt=9.5, bold=(j == 0), color=TEXT_DARK)

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_after = Pt(4)


def _find_figure_file(filename: str) -> Optional[Path]:
    direct = IMG_DIR / filename
    if direct.exists():
        return direct
    stem = Path(filename).stem
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        cand = IMG_DIR / f"{stem}{ext}"
        if cand.exists():
            return cand
    return None


def add_figure_slot(doc: Document, fig_num: int, filename: str, caption: str, guide: str) -> None:
    """若 docs/manual_images/<filename>（支持 png/jpg）存在则自动嵌入带细边框的高清图片，否则生成占位框。"""
    img_path = _find_figure_file(filename)
    if img_path is not None:
        tbl = doc.add_table(rows=1, cols=1)
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        tbl.autofit = False
        tbl.columns[0].width = Cm(15.6)
        cell = tbl.cell(0, 0)
        cell.width = Cm(15.6)
        set_cell_shading(cell, "FFFFFF")
        set_cell_margins(cell, top=60, bottom=60, left=60, right=60)
        set_table_borders(tbl, color="CBD5E1", sz="4")
        p_img = cell.paragraphs[0]
        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_img.paragraph_format.space_before = Pt(0)
        p_img.paragraph_format.space_after = Pt(0)
        # 经 Pillow 统一转标准 PNG 流，兼容无 JFIF 头的 JPEG / WebP 等截图格式
        buf = io.BytesIO()
        with PILImage.open(img_path) as im:
            im.convert("RGB").save(buf, format="PNG")
        buf.seek(0)
        p_img.add_run().add_picture(buf, width=Cm(15.2))
    else:
        tbl = doc.add_table(rows=1, cols=1)
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        tbl.autofit = False
        tbl.columns[0].width = Cm(15.6)
        cell = tbl.cell(0, 0)
        cell.width = Cm(15.6)
        set_cell_shading(cell, "F1F5F9")
        set_cell_margins(cell, top=220, bottom=220, left=180, right=180)
        tcPr = cell._tc.get_or_add_tcPr()
        tcPr.append(
            parse_xml(
                f'<w:tcBorders {nsdecls("w")}>'
                f'<w:top w:val="dashed" w:sz="8" w:space="0" w:color="94A3B8"/>'
                f'<w:bottom w:val="dashed" w:sz="8" w:space="0" w:color="94A3B8"/>'
                f'<w:left w:val="dashed" w:sz="8" w:space="0" w:color="94A3B8"/>'
                f'<w:right w:val="dashed" w:sz="8" w:space="0" w:color="94A3B8"/>'
                f"</w:tcBorders>"
            )
        )
        p1 = cell.paragraphs[0]
        p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p1.paragraph_format.space_after = Pt(4)
        r1 = p1.add_run(f"[ 待插入截图：图 {fig_num}（建议文件名：{filename}）]")
        apply_run_font(r1, size_pt=10.5, bold=True, color=PRIMARY)

        p2 = cell.add_paragraph()
        p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p2.paragraph_format.space_after = Pt(0)
        r2 = p2.add_run(f"建议截取画面：{guide}")
        apply_run_font(r2, size_pt=9.5, color=TEXT_MUTED)

    p_cap = doc.add_paragraph()
    p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_cap.paragraph_format.space_before = Pt(3)
    p_cap.paragraph_format.space_after = Pt(10)
    rc = p_cap.add_run(f"图 {fig_num}  {caption}")
    apply_run_font(rc, size_pt=9.5, bold=False, color=TEXT_MUTED)


def add_page_number_footer(section) -> None:
    footer = section.footer
    p = footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r1 = p.add_run("BL19U1 大分子晶体学线站 · MX DataTrans 操作手册   |   第 ")
    apply_run_font(r1, size_pt=8.5, color=TEXT_MUTED)
    fld = parse_xml(f'<w:fldSimple {nsdecls("w")} w:instr="PAGE"/>')
    p._p.append(fld)
    r2 = p.add_run(" 页")
    apply_run_font(r2, size_pt=8.5, color=TEXT_MUTED)


def build_manual() -> Path:
    doc = Document()

    # 页面边距设置 (A4)
    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.2)
    section.bottom_margin = Cm(2.2)
    section.left_margin = Cm(2.4)
    section.right_margin = Cm(2.4)
    section.different_first_page_header_footer = True
    add_page_number_footer(section)

    # 设置正文默认样式字体
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "微软雅黑"
    normal_style._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    normal_style.font.size = Pt(10.5)

    # ==================== 封面页 ====================
    top_bar = doc.add_table(rows=1, cols=1)
    top_bar.alignment = WD_TABLE_ALIGNMENT.CENTER
    top_bar.autofit = False
    top_bar.columns[0].width = Cm(16.2)
    c_bar = top_bar.cell(0, 0)
    c_bar.width = Cm(16.2)
    set_cell_shading(c_bar, "0F2942")
    set_cell_margins(c_bar, top=160, bottom=160, left=200, right=200)
    pb = c_bar.paragraphs[0]
    pb.paragraph_format.space_after = Pt(0)
    rb = pb.add_run("BL19U1  ·  SYNCHROTRON MACROMOLECULAR CRYSTALLOGRAPHY")
    apply_run_font(rb, size_pt=10, bold=True, color=RGBColor(0xBA, 0xE6, 0xFD))

    for _ in range(4):
        doc.add_paragraph()

    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p_title.paragraph_format.space_after = Pt(10)
    rt = p_title.add_run("大分子晶体学线站\n用户数据拷贝系统操作手册")
    apply_run_font(rt, size_pt=26, bold=True, color=NAVY)

    p_sub = doc.add_paragraph()
    p_sub.paragraph_format.space_after = Pt(24)
    rs = p_sub.add_run("MX Beamline DataTrans（v1.0）\n现场拷盘 · 边采边拷自动同步 · 局域网本机下载 · 线站运维管理")
    apply_run_font(rs, size_pt=12.5, color=ACCENT)

    for _ in range(4):
        doc.add_paragraph()

    add_styled_table(
        doc,
        headers=["文档属性", "说明"],
        rows=[
            ("适用线站", "BL19U1 大分子晶体学线站（Pilatus 6M + MXCuBE + ISPyB + LLDAP）"),
            ("适用对象", "到站开展晶体衍射实验的科研用户、线站值班人员与系统管理员"),
            ("核心架构", "借鉴 ESRF MX Backup & Data Portal 理念，源存储只读隔离，纯内网运行"),
            ("文档版本", "v1.0（2026年12月）"),
        ],
        col_widths_cm=[4.2, 12.0],
    )

    doc.add_page_break()

    # ==================== 第 1 章 ====================
    add_heading_1(doc, "1. 系统简介与使用前准备")

    add_heading_2(doc, "1.1 系统简介")
    add_body(
        doc,
        "MX DataTrans 是专为大分子晶体学线站打造的专用数据拷贝平台，运行于控制室独立拷贝工作站上。用户无需手动配置 FileZilla、SFTP 端口或复杂命令行，只需使用线站分配的 LLDAP 账号登录网页，即可在极简的左右分栏界面中看到自己的实验数据文件夹，一键将数据安全、高速地拷贝到移动硬盘或下载到局域网本机。",
    )
    add_styled_table(
        doc,
        headers=["对比维度", "传统 FileZilla (SFTP)", "MX DataTrans 专用拷贝系统"],
        rows=[
            ("操作门槛", "需手动填 IP/端口/路径，易找错目录", "登录即只看到本人文件夹，勾选即可一键拷贝"),
            ("Pilatus 6M 拷贝速度", "25~55 MB/s（数万个 .cbf 握手 + SSH 加密慢）", "90~150+ MB/s（零加密、顺序写盘，快 2~4 倍）"),
            ("边采边拷能力", "反复弹窗确认覆盖，易漏新帧", "支持手动增量补齐 + 全自动每 30 秒边采边拷"),
            ("数据与采数安全", "易误删文件或多人并发打满 NFS 拖慢采数", "源目录内核级只读、全局限速自动平分、防串盘锁定"),
            ("结果确认", "无统一清单，热拔盘易丢缓存", "自动校验 + 随盘生成交付报告 + 一键安全弹出"),
        ],
        col_widths_cm=[3.6, 6.2, 6.4],
    )

    add_heading_2(doc, "1.2 移动硬盘准备建议")
    add_bullet(doc, "接口与容量：", "建议携带 USB 3.0 / 3.2 / Type-C 接口的大容量移动硬盘或固态硬盘（Pilatus 6M 单次机时通常产生几十 GB 至数百 GB 数据，建议预留 500 GB 以上可用空间）。")
    add_bullet(doc, "文件系统格式：", "强烈推荐使用 exFAT（Windows / macOS / Linux 通用）或 NTFS。请勿使用 FAT32（单文件上限 4GB 且海量小文件极慢）或 macOS 专有 APFS/HFS+（Linux 下只读不可写）。")
    add_callout(
        doc,
        "特别提醒（Windows NTFS 移动硬盘注意事项）",
        "如果您的 NTFS 移动硬盘上次在 Windows 电脑上未点“安全删除硬件”直接拔出（或电脑开启了快速启动休眠），Linux 拷贝机为保护数据会自动将其挂载为只读，导致无法写入。遇到此提示时，只需将硬盘插回 Windows 电脑执行一次“安全弹出”即可恢复正常。",
        kind="warn",
    )

    # ==================== 第 2 章 ====================
    add_heading_1(doc, "2. 系统访问与账号登录")
    add_bullet(doc, "控制室拷贝工作站：", "拷贝机屏幕已默认打开本系统页面（如关闭，双击桌面浏览器访问 http://127.0.0.1:8000）。")
    add_bullet(doc, "局域网其他电脑：", "线站内网的辅助电脑或数据处理机，打开浏览器输入 http://<拷贝机IP>:8000 即可访问，支持多组用户同时各自操作，无需挤在同一台显示器前。")
    add_bullet(doc, "登录账号：", "输入线站分配的 LLDAP 账号和密码（可点击密码框右侧「显示」核对输入），点击「登录」进入工作台。")

    add_figure_slot(
        doc,
        fig_num=1,
        filename="fig1_login.png",
        caption="MX DataTrans 登录界面",
        guide="浏览器全屏打开登录页（退出登录后按 Ctrl+F5），展示左右分屏同步辐射衍射背景与账号密码表单。",
    )

    add_callout(
        doc,
        "数据隐私与只读安全机制",
        "系统严格依据您的 LLDAP 账号与课题归属（ISPyB）隔离目录权限，登录后只能浏览和拷贝您本人所属课题的数据，完全无法看到其他课题组目录。同时拷贝机对线站 /ramdisk 存储采用内核级只读挂载，任何操作都不会修改或删除原始采集数据。",
        kind="info",
    )

    # ==================== 第 3 章 ====================
    add_heading_1(doc, "3. 主工作台界面说明")
    add_body(
        doc,
        "登录成功后进入极简左右分栏工作台，所有操作从左到右一目了然：",
    )
    add_bullet(doc, "顶部状态栏：", "显示线站标识（BL19U1）、当前登录用户姓名以及「退出登录」按钮（管理员账号还会显示「管理设置」入口）。")
    add_bullet(doc, "左侧栏（第 ① 步：移动硬盘 / U 盘）：", "列出当前插在拷贝主机上的所有移动硬盘，显示卷标、文件系统类型、可用/总容量以及「安全弹出」按钮；下方蓝框提示当前的 U 盘存放位置。")
    add_bullet(doc, "右侧栏（第 ② 步：勾选要拷贝的数据文件夹）：", "直接展示您当前账号的实验数据文件夹、文件数量、总大小与更新时间；点击文件夹名称可进入下一级目录，点击表头复选框可一键全选。")
    add_bullet(doc, "右下区（第 ③ 步：拷贝与同步进度）：", "平时自动隐藏保持界面清爽，发起拷贝或自动同步后自动出现，实时显示进度、速度、剩余时间、报错诊断与安全弹出入口。")

    add_figure_slot(
        doc,
        fig_num=2,
        filename="fig2_workspace.png",
        caption="主工作台左右分栏界面",
        guide="以普通用户（如 mxuser1）登录后截取整个主工作台，包含左侧移动硬盘卡片与右侧实验数据文件夹列表。",
    )

    # ==================== 第 4 章 ====================
    add_heading_1(doc, "4. 标准现场拷盘流程（4 步完成）")

    add_heading_2(doc, "步骤 1：插入并选中您的移动硬盘")
    add_body(
        doc,
        "将移动硬盘插入拷贝主机的 USB 3.0 / Type-C 接口（多组共用时请插在带独立供电的 USB Hub 上），等待 2~3 秒后点击左侧「刷新」按钮，确认您的硬盘出现并单击选中（蓝色边框表示已选中）。",
    )
    add_body(
        doc,
        "当 2~3 组用户同时拷盘时，如果某块硬盘正在被其他用户的任务写入，您界面上该盘会自动置灰并标红显示「占用中」，无法点击，彻底避免误将您的数据拷进他人硬盘。",
        bold_prefix="多组防串盘保护：",
    )

    add_heading_2(doc, "步骤 2（可选）：双击硬盘选择或新建目标文件夹")
    add_body(
        doc,
        "如果您不手动指定目录，系统会默认在硬盘根目录下自动创建一个以「BL19U1_课题号_当天日期」命名的文件夹，避免将您硬盘根目录拷乱。",
    )
    add_body(
        doc,
        "如果您希望拷入硬盘中的指定文件夹，直接【双击左侧对应的移动硬盘卡片】，即可弹出硬盘目录窗口：",
        bold_prefix="自定义目标位置：",
    )
    add_bullet(doc, "进入子目录：", "单击列表中的文件夹即可逐级进入，点「返回上一级」退回。")
    add_bullet(doc, "新建文件夹：", "在顶部输入框键入新文件夹名（如 20261231_激酶A），点击「新建文件夹」即会自动创建并进入该目录。")
    add_bullet(doc, "确认位置：", "点击右下角「就拷到这里」生效；如果想改回自动命名，点击左下角「恢复默认自动建目录」。")

    add_figure_slot(
        doc,
        fig_num=3,
        filename="fig3_usb_picker.png",
        caption="双击移动硬盘浏览目录与新建目标文件夹弹窗",
        guide="双击左侧某块移动硬盘卡片打开弹窗（可先新建 1~2 个示例文件夹再截图，效果最直观）。",
    )

    add_heading_2(doc, "步骤 3：勾选文件夹并点击「增量拷贝到 U 盘」")
    add_body(
        doc,
        "在右侧列表中勾选需要拷贝的文件夹（可勾选整个机时文件夹，也可点击文件夹进入勾选其中的 RAW_DATA、PROCESSED_DATA 等子目录），底部会实时汇总已选数量与总数据量。确认无误后点击蓝色主按钮「增量拷贝到 U 盘」。",
    )
    add_body(
        doc,
        "系统启动前会自动静默检查空间余量、可写性与 FAT32 限制：一切正常直接开始拷贝，仅在发现异常时弹窗提示。拷贝过程中下方实时刷新进度条、当前速度（MB/s）和预计剩余时间。",
    )
    add_body(
        doc,
        "该模式默认开启增量同步。若实验做到一半先拷了一次，之后新收了一批衍射图，只需保持目标位置不变，点击已完成任务上的「再次增量补齐」（或重新勾选再点拷贝），系统会自动跳过已经拷好的 .cbf 文件，只补拷新增文件。",
        bold_prefix="增量补齐特性：",
    )

    add_figure_slot(
        doc,
        fig_num=4,
        filename="fig4_copy_progress.png",
        caption="拷贝进度条与完成校验后的交付操作栏",
        guide="勾选文件夹点击「增量拷贝到 U 盘」后，截取第 ③ 步拷贝进度与完成后的绿色提示栏（含「再次增量补齐」与「安全弹出 U 盘」按钮）。",
    )

    add_heading_2(doc, "步骤 4：核对报告并点击「安全弹出 U 盘」")
    add_body(
        doc,
        "拷贝完成后系统会自动比对源与目标的文件总数及总字节数，并在目标文件夹下生成一份交付清单文件 COPY_REPORT_<任务号>.txt（含文件数、总大小与校验结论）。",
    )
    add_callout(
        doc,
        "严禁直接热拔移动硬盘！",
        "拷贝完成后，务必点击绿色「安全弹出 U 盘」按钮（或左侧硬盘卡片上的「安全弹出」）。系统会在后台执行内核缓存落盘（sync）并卸载断电，看到顶部弹出绿色提示“现在可以拔出硬盘”后再拔下数据线，切勿直接热拔导致文件丢失或硬盘文件系统损坏！",
        kind="warn",
    )

    # ==================== 第 5 章 ====================
    add_heading_1(doc, "5. 进阶取数方式：边采边拷与本机下载")

    add_heading_2(doc, "5.1 全自动「边采边拷（自动同步）」")
    add_body(
        doc,
        "当您有一整晚或持续数小时的 Pilatus 6M 数据采集任务时，无需等到机时全部结束再干等拷贝，可直接开启全自动边采边拷：",
    )
    add_bullet(doc, "1. 开启同步：", "选中移动硬盘并勾选正在采数的目标文件夹，点击青色按钮「边采边拷（自动同步）」。")
    add_bullet(doc, "2. 自动安全同步：", "后台每隔 30 秒自动扫描并增量同步新增的 .cbf 文件。为防止拷到探测器尚未写完的半截帧，系统会自动跳过最近 3 秒内刚修改的文件，待其落盘后在下一轮同步。")
    add_bullet(doc, "3. 实时控制：", "在进度区可查看已同步轮次、累计文件数与最近同步时间；如需立刻同步，可点「立即同步一次」。")
    add_bullet(doc, "4. 停止收尾与弹出：", "当界面显示绿色「当前已全部同步 · 等待新数据」且确认采集全部结束后，点击右上角「结束同步并校验」——系统会立即执行最后一轮无跳过全量补齐、完整性校验、写入 SYNC_REPORT_<编号>.txt 报告并解锁硬盘，随后点击「安全弹出 U 盘」即可带走数据。")

    add_figure_slot(
        doc,
        fig_num=5,
        filename="fig5_autosync.png",
        caption="边采边拷（自动同步）实时运行状态",
        guide="勾选文件夹后点击「边采边拷（自动同步）」，截取下方青色边框的实时监听卡片（含已同步轮次、「立即同步一次」和「停止并最终补齐」按钮）。",
    )

    add_heading_2(doc, "5.2 局域网其他电脑「下载到本机 (.tar)」")
    add_body(
        doc,
        "如果您坐在局域网内的数据处理工作站或个人电脑前，希望直接把部分实验数据（如自动处理结果或几 GB 左右的原始数据）拉到当前电脑，无需往拷贝机插 U 盘：",
    )
    add_bullet(doc, "操作步骤：", "用局域网电脑浏览器登录 http://<拷贝机IP>:8000 → 勾选右侧要下载的文件夹 → 点击底部「下载到本机 (.tar)」，浏览器将直接开始高速下载。")
    add_bullet(doc, "技术特点：", "后端采用无压缩流式 .tar 直传（不占服务器临时空间、不吃客户端内存），在千兆内网下可接近跑满 100 MB/s。下载完成后使用 Windows 11 自带解压 / 7-Zip / Linux tar -xf 命令即可快速展开。")
    add_body(
        doc,
        "提示：数十 GB 以上超大规模数据仍建议直接插移动硬盘到拷贝机，最稳定且省去解压步骤。",
        bold_prefix="适用建议：",
    )

    # ==================== 第 6 章 ====================
    add_heading_1(doc, "6. 报错诊断与常见问题排查（FAQ）")

    add_heading_2(doc, "6.1 拷贝中途报错与一键续拷")
    add_body(
        doc,
        "若拷贝过程中出现异常，任务卡片会展示红色诊断框，明确列出：中文报错原因、精确的「出错文件夹」和「出错文件」。",
    )
    add_bullet(doc, "致命错误（自动中断）：", "如移动硬盘空间耗尽、USB 线松动掉盘、硬盘坏道 I/O 错误、硬盘意外变只读等，系统会立即停止写入以保护数据。")
    add_bullet(doc, "非致命单文件错误（记录并继续）：", "如源 NFS 上个别文件无读取权限或临时文件消失，系统会将其记入报错清单并继续拷贝其余正常文件，结束后集中高亮列出。")
    add_bullet(doc, "一键断点续拷：", "排除问题（如插紧 USB 线、清理空间或换盘）后，直接点击失败卡片右上角的「继续增量续拷」，前面已经拷好的 .cbf 不会重拷。")

    add_heading_2(doc, "6.2 常见问题速查表")
    add_styled_table(
        doc,
        headers=["现象 / 提示", "常见原因", "解决方法"],
        rows=[
            ("插上硬盘刷新后看不到", "USB 供电不足或系统未自动挂载", "换插到带独立外接电源的 USB 3.0 Hub 接口，等 3 秒再点「刷新」"),
            ("提示硬盘为只读无法写入", "NTFS 上次在 Windows 未安全弹出，或盘是 Mac APFS 格式", "NTFS 盘插回 Windows 执行一次“安全删除”；Mac 盘请换用 exFAT 硬盘"),
            ("提示 FAT32 单文件超 4GB", "移动硬盘为老旧 FAT32 格式", "更换 exFAT 或 NTFS 格式的大容量移动硬盘"),
            ("硬盘显示「占用中」点不了", "其他课题组正在往该盘拷贝或自动同步", "请核对卷标并选择您自己的移动硬盘，勿插拔他人硬盘"),
            ("点「安全弹出」提示无法卸载", "该盘仍有正在拷贝或处于「边采边拷」状态的任务", "等待拷贝完成，或先点「结束同步并校验」后再安全弹出"),
            ("登录后提示暂无数据目录", "账号尚未在 ISPyB 分配机时或尚未开始采数写盘", "联系线站值班老师核对 LLDAP 账号与 /ramdisk 目录归属"),
        ],
        col_widths_cm=[4.4, 5.2, 6.6],
    )

    # ==================== 第 7 章（管理员附录） ====================
    add_heading_1(doc, "7. 附录：线站管理员运维指南")

    add_heading_2(doc, "7.1 全局 NFS 保护限速与审计日志")
    add_body(
        doc,
        "使用属于 lldap_admin 或 beamline_admins 组的管理员账号登录后，右上角会出现「管理设置」按钮，点击即可打开管理弹窗：",
    )
    add_bullet(doc, "全局总带宽限速（自动平分）：", "提供三档快捷预设——「采数保护 60 MB/s」（默认，保障 Pilatus 6M 采数不掉帧）、「标准 100 MB/s」、「维护高速 200 MB/s」，也支持自定义输入。多组同时拷盘时系统自动按盘数平分总带宽。")
    add_bullet(doc, "审计日志：", "实时记录用户登录、新建目录、拷贝/同步起止、局域网下载、安全弹出与报错明细，持久化存储于 SQLite 数据库中。")

    add_figure_slot(
        doc,
        fig_num=6,
        filename="fig6_admin_modal.png",
        caption="管理员设置弹窗（全局 NFS 保护限速与审计日志）",
        guide="以管理员账号（如 admin）登录，点击右上角「管理设置」按钮，截取限速档位与最近操作日志弹窗。",
    )

    add_heading_2(doc, "7.2 拷贝机生产环境常用检查命令")
    add_styled_table(
        doc,
        headers=["检查项", "Linux 拷贝工作站命令"],
        rows=[
            ("确认 /ramdisk 为只读挂载", "findmnt /ramdisk   （OPTIONS 应包含 ro,noatime,nodiratime）"),
            ("查看拷贝服务运行状态", "sudo systemctl status mx-datatrans"),
            ("查看实时服务日志", "sudo journalctl -u mx-datatrans -f"),
            ("测试 LLDAP 3890 端口连通", "nc -zv <LLDAP_HOST> 3890"),
            ("查看外接 USB 盘及文件系统", "lsblk -o NAME,LABEL,FSTYPE,SIZE,MOUNTPOINT,RO"),
        ],
        col_widths_cm=[5.2, 11.0],
    )

    OUTPUT_DOCX.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(OUTPUT_DOCX))
    return OUTPUT_DOCX


if __name__ == "__main__":
    out = build_manual()
    print(f"Manual generated successfully: {out}")
