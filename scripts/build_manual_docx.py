from __future__ import annotations

import io
from pathlib import Path
from typing import List, Optional, Tuple

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image as PILImage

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

    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.2)
    section.bottom_margin = Cm(2.2)
    section.left_margin = Cm(2.4)
    section.right_margin = Cm(2.4)
    section.different_first_page_header_footer = True
    add_page_number_footer(section)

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
    rs = p_sub.add_run("MX Beamline DataTrans（v1.1 生产实测版）\n现场拷盘 · 边采边拷自动同步 · 局域网本机下载 · Windows/Linux 运维管理")
    apply_run_font(rs, size_pt=12.5, color=ACCENT)

    for _ in range(4):
        doc.add_paragraph()

    add_styled_table(
        doc,
        headers=["文档属性", "说明"],
        rows=[
            ("适用线站", "BL19U1 大分子晶体学线站（Pilatus 6M + MXCuBE + ISPyB + LLDAP）"),
            ("适用对象", "到站开展晶体衍射实验的科研用户、线站值班人员与系统管理员"),
            ("数据目录规则", "普通用户登录直达 /ramdisk/<opid+number>（Windows 拷贝机映射为 Z:\\<opid+number>）"),
            ("运行模式", "纯内网零外链运行（可断互联网）；同时支持 Windows 备份机与 Linux 备份机"),
            ("文档版本", "v1.1（2027年1月 · 已同步真实 LLDAP/ISPyB 联调与后台自启）"),
        ],
        col_widths_cm=[4.2, 12.0],
    )

    doc.add_page_break()

    # ==================== 第 1 章 ====================
    add_heading_1(doc, "1. 系统简介与使用前准备")

    add_heading_2(doc, "1.1 系统简介")
    add_body(
        doc,
        "MX DataTrans 是专为 BL19U1 大分子晶体学线站打造的专用数据拷贝平台，运行于控制室独立拷贝工作站上。用户无需手动配置 FileZilla、SFTP 端口或记忆路径，只需使用线站分配的 LLDAP 账号（如 opid501620）登录网页，即可在极简的左右分栏界面中直接看到本人专属目录，一键高速拷贝到移动硬盘或下载到局域网本机。",
    )
    add_styled_table(
        doc,
        headers=["对比维度", "传统 FileZilla (SFTP)", "MX DataTrans 专用拷贝系统"],
        rows=[
            ("操作门槛", "需手动填 IP/端口/路径，易找错目录", "登录直达本人 <opid> 文件夹，勾选即可一键拷贝"),
            ("Pilatus 6M 拷贝速度", "25~55 MB/s（数万个 .cbf 握手 + SSH 加密慢）", "零加密 + 大块顺序写盘 / 4 线程预读，快 2~4 倍"),
            ("边采边拷能力", "反复弹窗确认覆盖，易漏后台处理结果", "支持手动增量补齐 + 全自动每 30 秒边采边拷（不误停）"),
            ("数据与采数安全", "易误删文件或多人并发打满存储拖慢采数", "只读访问源存储、全局限速自动平分、防串盘锁定"),
            ("结果确认", "无统一清单，热拔盘易丢缓存", "自动校验 + 随盘生成交付报告 + 一键安全弹出"),
        ],
        col_widths_cm=[3.6, 6.2, 6.4],
    )

    add_heading_2(doc, "1.2 移动硬盘准备建议")
    add_bullet(doc, "接口与容量：", "建议携带 USB 3.0 / 3.2 / Type-C 接口的大容量移动硬盘或固态硬盘（Pilatus 6M 单次机时通常产生几十 GB 至数百 GB 数据，建议预留 500 GB 以上可用空间）。")
    add_bullet(doc, "文件系统格式：", "强烈推荐使用 exFAT（Windows / macOS / Linux 通用）或 NTFS。请勿使用 FAT32（单文件上限 4GB 且海量小文件极慢）或 macOS 专有 APFS/HFS+。")
    add_callout(
        doc,
        "多组并发插盘提示（防掉盘）",
        "支持 2~3 组用户同时拷盘。请将移动硬盘插入桌面带独立 12V 外接电源的 USB 3.2 Hub 上，避免多块机械移动硬盘同时启动导致主板 USB 供电不足而掉盘报错。",
        kind="warn",
    )

    # ==================== 第 2 章 ====================
    add_heading_1(doc, "2. 系统访问与账号登录")
    add_bullet(doc, "控制室拷贝工作站：", "打开浏览器访问 http://127.0.0.1:8000。")
    add_bullet(doc, "局域网其他电脑：", "线站内网辅助电脑或办公室/处理机打开浏览器输入 http://<拷贝机IP>:8000 即可访问，多组用户可各自在电脑上操作，无需挤在同一台显示器前。")
    add_bullet(doc, "登录账号：", "输入线站 LLDAP 账号（填 opid+数字 用户名，如 opid501620，无需填邮箱）及密码，点击「登录」。")

    add_figure_slot(
        doc,
        fig_num=1,
        filename="fig1_login.png",
        caption="MX DataTrans 登录界面",
        guide="浏览器全屏打开登录页。",
    )

    add_callout(
        doc,
        "数据隔离与离线安全原则",
        "普通用户登录后只能访问本人专属目录 /ramdisk/<opid+number>（Windows 下为 Z:\\<opid+number>），完全无法查看其他课题组文件夹。系统完全不依赖外网，拷贝机可彻底断开互联网，仅保留线站内网即可运行。",
        kind="info",
    )

    # ==================== 第 3 章 ====================
    add_heading_1(doc, "3. 主工作台界面说明")
    add_body(doc, "登录成功后进入极简左右分栏工作台，从左到右一目了然：")
    add_bullet(doc, "左侧栏（① 移动硬盘 / U 盘）：", "自动识别插在拷贝主机上的所有外接 U 盘与移动硬盘（自动屏蔽系统盘 C: 与源数据盘 Z:），显示卷标、文件系统、可用容量与「安全弹出」按钮；下方蓝框提示当前 U 盘存放位置。")
    add_bullet(doc, "右侧栏（② 勾选要拷贝的数据文件夹）：", "直接展示当前账号下的文件夹，按最新修改时间倒序排列（当天最新采集目录排最上面），进入文件夹后 .cbf 衍射图按编号正序排列（00001.cbf → 10319.cbf）。为保证万帧目录秒开，单目录超过 300 项时默认预览前 300 项并支持一键展开全部。")
    add_bullet(doc, "右下区（③ 拷贝与同步进度）：", "有任务时自动展示，实时推送进度、速度、剩余时间、精准报错诊断与安全弹出入口。")

    add_figure_slot(
        doc,
        fig_num=2,
        filename="fig2_workspace.png",
        caption="主工作台左右分栏界面",
        guide="普通用户登录后截取整个主工作台。",
    )

    # ==================== 第 4 章 ====================
    add_heading_1(doc, "4. 标准现场拷盘流程（4 步完成）")

    add_heading_2(doc, "步骤 1：插入并选中您的移动硬盘")
    add_body(
        doc,
        "将移动硬盘插入拷贝主机的外接 USB 3.2 接口，等待 2~3 秒点击左侧「刷新」，单击选中您的移动硬盘（蓝色边框表示已选中）。",
    )
    add_body(
        doc,
        "若某块硬盘正在被其他课题组拷贝或自动同步，您的界面上该盘会自动置灰标红显示「占用中」且禁止选择，彻底防止串盘。",
        bold_prefix="多组防串盘保护：",
    )

    add_heading_2(doc, "步骤 2（可选）：双击硬盘选择或新建目标文件夹")
    add_body(
        doc,
        "默认情况下，系统会在您的移动硬盘根目录自动创建「BL19U1_课题号_当天日期」文件夹存放数据。如需拷入指定目录，直接【双击左侧对应的移动硬盘卡片】，即可浏览已有目录、新建文件夹并点「就拷到这里」（也可点「恢复默认自动建目录」）。",
    )

    add_figure_slot(
        doc,
        fig_num=3,
        filename="fig3_usb_picker.png",
        caption="双击移动硬盘浏览目录与新建目标文件夹弹窗",
        guide="双击左侧硬盘卡片打开弹窗。",
    )

    add_heading_2(doc, "步骤 3：勾选文件夹并点击「增量拷贝到 U 盘」")
    add_body(
        doc,
        "在右侧勾选要拷贝的文件夹，点击「增量拷贝到 U 盘」。后台会自动静默检查剩余空间、可写性与 FAT32 限制，正常则立即开始拷贝；该模式默认增量同步，实验做到一半先拷过一次后，点击已完成任务上的「再次增量补齐」会自动跳过已拷 .cbf，只补新增文件。",
    )

    add_figure_slot(
        doc,
        fig_num=4,
        filename="fig4_copy_progress.png",
        caption="增量拷贝完成与交付操作栏",
        guide="展示已完成进度条、再次增量补齐与安全弹出按钮。",
    )

    add_heading_2(doc, "步骤 4：核对报告并点击「安全弹出 U 盘」")
    add_body(
        doc,
        "拷贝完成后自动校验文件总数与总字节数，并在目标目录生成随盘交付清单 COPY_REPORT_<任务号>.txt。拔盘前务必点击绿色「安全弹出 U 盘」，待界面弹出安全拔出提示后再拔下数据线。",
    )
    add_callout(
        doc,
        "严禁直接热拔移动硬盘！",
        "几万个 .cbf 文件可能仍停留在系统写缓存中，直接热拔极易造成文件缺失或硬盘文件系统损坏，务必先点「安全弹出 U 盘」。",
        kind="warn",
    )

    # ==================== 第 5 章 ====================
    add_heading_1(doc, "5. 进阶取数方式：边采边拷与本机下载")

    add_heading_2(doc, "5.1 全自动「边采边拷（自动同步）」")
    add_body(
        doc,
        "长时间采数时，勾选整个实验父文件夹（同时包含原始图和后续生成的处理目录），点击「边采边拷（自动同步）」：",
    )
    add_bullet(doc, "1. 自动每 30 秒增量同步：", "自动跳过最近 3 秒内刚修改的未写完 .cbf 帧，绝不拷到半截文件。")
    add_bullet(doc, "2. 等待后台处理绝不误停：", "每轮拷齐后状态变为绿色「当前已全部同步 · 等待新数据」，并显示已同步文件数与源目录总数。即使 MXCuBE 采完后后台 fastdp / autoPROC / XDS 还在跑、半小时后才落盘，同步任务也会持续安静守候，处理结果一落盘 30 秒内自动补齐，绝不会自己提前结束。")
    add_bullet(doc, "3. 结束收尾与安全拔盘：", "确认采数与后台处理全部完成后，点击右上角「结束同步并校验」，系统会执行最终全量补齐、完整性校验、生成 SYNC_REPORT_<编号>.txt 并解锁硬盘，随后点击「安全弹出 U 盘」。")

    add_figure_slot(
        doc,
        fig_num=5,
        filename="fig5_autosync.png",
        caption="边采边拷（自动同步）运行状态卡片",
        guide="截取边采边拷运行状态卡片。",
    )

    add_heading_2(doc, "5.2 局域网电脑「下载到本机 (.tar)」")
    add_body(
        doc,
        "在局域网其他电脑（如数据处理机、办公室电脑）打开网页，勾选文件夹点击「下载到本机 (.tar)」，无需插 U 盘即可将所选目录打包为无压缩 .tar 直接流式下载到当前电脑（后端 4 线程并行预读，不占服务器临时空间、不吃浏览器内存）。下载完成后可用 Windows 11 自带解压、7-Zip 或 Linux tar -xf 快速展开。",
    )
    add_body(
        doc,
        "若跨网段（如办公室 10.205 网段访问线站 10.30 网段）下载速度受限于办公网络带宽，大规模几十 GB 数据仍建议直接插移动硬盘到控制室拷贝机。",
        bold_prefix="速度提示：",
    )

    # ==================== 第 6 章 ====================
    add_heading_1(doc, "6. 报错诊断与常见问题排查（FAQ）")

    add_heading_2(doc, "6.1 拷贝报错分级与一键断点续拷")
    add_bullet(doc, "精准定位：", "出错时任务卡片红色诊断框会直接显示中文原因、精确的「出错文件夹」与「出错文件」。")
    add_bullet(doc, "致命错误（立即中断）：", "硬盘空间已满、USB 掉盘/坏道（I/O 错误）、硬盘变只读、FAT32 超 4GB，系统立刻停止并保留已拷进度。")
    add_bullet(doc, "非致命单文件错误（记录并继续）：", "个别源文件无权限或采数瞬间临时文件消失，系统记入清单并继续把其余文件拷完。")
    add_bullet(doc, "一键续拷：", "排除异常后点击失败卡片右上角「继续增量续拷」，已拷好的 .cbf 自动跳过不重拷。")

    add_heading_2(doc, "6.2 常见问题速查表")
    add_styled_table(
        doc,
        headers=["现象 / 提示", "常见原因", "解决方法"],
        rows=[
            ("账号密码登录报错误", "填了邮箱而非 opid 用户名，或 LLDAP 密码不符", "账号填 opid+数字（如 opid3）；在 10.30.61.223:17170 核对或重置密码"),
            ("插上硬盘刷新看不到", "USB 供电不足，或非 USB 总线设备", "换插到独立供电 USB 3.2 Hub 等 3 秒再点「刷新」"),
            ("硬盘显示「占用中」点不了", "其他用户正在往该盘拷贝或边采边拷", "核对卷标选择您自己的移动硬盘，勿插拔他人硬盘"),
            ("点「安全弹出」失败", "该盘仍有运行中的拷贝或边采边拷任务", "等待拷贝完成，或先点「结束同步并校验」后再弹出"),
            ("Windows 拷盘速度偏慢", "Windows Defender 实时扫描几万个 .cbf 文件", "在 Windows 安全中心将 Z:\\ 与目标硬盘加入排除项"),
            ("登录后提示暂无目录", "该 opid 在 /ramdisk 下尚未创建数据文件夹", "确认是否已开始采数建目录，或联系值班老师核对"),
        ],
        col_widths_cm=[4.3, 5.1, 6.8],
    )

    # ==================== 第 7 章（管理员与双平台运维附录） ====================
    add_heading_1(doc, "7. 附录：线站管理员与双平台运维指南")

    add_heading_2(doc, "7.1 管理员限速与审计日志")
    add_body(
        doc,
        "使用属于 lldap_admin / Manager / Localcontact 组的管理员账号登录后，可查看全部 /ramdisk 目录，且右上角显示「管理设置」按钮：可一键切换全局总带宽限速（60 / 100 / 200 MB/s，多组并发自动平分）并查看全员操作审计日志。",
    )

    add_figure_slot(
        doc,
        fig_num=6,
        filename="fig6_admin_modal.png",
        caption="管理员设置弹窗（全局限速与审计日志，左侧同步展示防串盘占用锁效果）",
        guide="管理员点击「管理设置」弹窗截图。",
    )

    add_heading_2(doc, "7.2 Windows 拷贝机后台自启与常用运维命令（当前试运行）")
    add_styled_table(
        doc,
        headers=["运维操作", "在 D:\\bl19u1-DataTrans 下执行的 PowerShell 命令"],
        rows=[
            ("一键配置开机自启并后台启动", "powershell -ExecutionPolicy Bypass -File .\\deploy\\windows\\install_autostart.ps1"),
            ("拉取最新代码并重启后台服务", "git pull; powershell -ExecutionPolicy Bypass -File .\\deploy\\windows\\restart_service.ps1"),
            ("停止服务并取消开机自启", "powershell -ExecutionPolicy Bypass -File .\\deploy\\windows\\stop_and_uninstall.ps1"),
            ("查看后台运行日志", "Get-Content .\\logs\\server.log -Tail 50 -Wait"),
            ("放行局域网 8000 端口（管理员）", "New-NetFirewallRule -DisplayName \"MX-DataTrans-8000\" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow"),
        ],
        col_widths_cm=[5.2, 11.0],
    )

    add_heading_2(doc, "7.3 后续迁移至 Linux 拷贝机（Ubuntu 24.04 / Rocky 9）步骤")
    add_bullet(doc, "1. 只读挂载 NFS：", "按 deploy/fstab.example 将 10.30.61.80:/ramdisk 以 ro,noatime,nodiratime 只读挂载至 /ramdisk（要求 Linux 内核 ≥ 5.15 以启用原生高速 ntfs3/exfat 驱动）。")
    add_bullet(doc, "2. 复用配置：", "克隆仓库并复制 .env，只需将 DATA_ROOT=Z:\\ 改为 DATA_ROOT=/ramdisk，代码无需任何改动。")
    add_bullet(doc, "3. 托管开机自启：", "部署 deploy/mx-datatrans.service（systemd），自动启用原生 rsync 与 udisksctl 安全断电。")

    OUTPUT_DOCX.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(OUTPUT_DOCX))
    return OUTPUT_DOCX


if __name__ == "__main__":
    out = build_manual()
    print(f"Manual generated successfully: {out}")
