"""Review export stays in the workbench. RPC only reads scoped data pages."""
from copy import deepcopy
from uuid import uuid4

from PySide6.QtCore import QBuffer, QIODevice, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QLabel,
                               QProgressDialog, QVBoxLayout)
from .board_lab.review_export import LABELS, ReviewPages, package, redacted, write_archive


def scope(studio):
    base,branch=studio.comparison_scope()
    return dict(studio.scope(),base_mirror_id=base,base_branch_id=branch)


def snapshot(s):
    selected=scope(s)
    rows={key:[] for key in LABELS}
    totals={}
    mode='drc' if s.issue_mode=='open' else s.issue_mode
    rows[mode]=s.issue_rows
    totals[mode]=s.issue_total
    baseline=(selected['base_mirror_id'],selected['base_branch_id'])
    diff=s.diff_summary
    if (diff.get('base_mirror_id'),diff.get('base_branch_id'))==baseline:
        rows['diff']=s.diff_rows
        totals['diff']=diff.get('total')
    else:
        diff={}
    changes=s.ext.change_scope
    if changes and (changes['base_mirror_id'],changes['base_branch_id'])==baseline:
        section=changes['kind']+'_changes'
        rows[section]=s.ext.changes
        totals[section]=changes['total']
    else:
        changes=None
    rows['notes']=s.ext.notes
    if s.ext.notes_loaded:
        totals['notes']=len(s.ext.notes)
    run=getattr(s.page.routing,'run_snapshot',None)
    if run and run.get('parameters',{}).get('mirror_id')!=selected['mirror_id']:
        run=None
    if run:
        rows['tasks']=[dict(id=run['id'],state=run['state'],result_state=(run.get('result') or {}).get('state'))]
    local_view=dict(metrics=s.metrics,comparison_scope=diff,native_receipt=s.write_status,
                    layer_analysis=s.analysis,issue_kind=s.issue_mode,next_issue_offset=s.issue_next,
                    change_filter=changes,resources=s.last_resources,samples=list(s.samples),view=s.canvas.ui_state(),
                    profile=s.page.routing.profile,run=run,writeback_review=s.review)
    return deepcopy(dict(board=s.page._header,scope=selected,items=rows,totals=totals,
                         selected_task=run['id'] if run else None,local_view=local_view))


def plain_label(text=''):
    label=QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    return label


class Preview(QDialog):
    def __init__(self,parent,data,image):
        super().__init__(parent)
        self.setWindowTitle('保存前预览 · '+('完整审阅包' if data['complete'] else '画布快照'))
        self.setMinimumWidth(560)
        layout=QVBoxLayout(self)
        title=plain_label('完整审阅包' if data['complete'] else '画布快照')
        font=title.font()
        font.setBold(True)
        font.setPointSize(13)
        title.setFont(font)
        layout.addWidget(title)
        layout.addWidget(plain_label(data['description']))
        table=QGridLayout()
        table.setHorizontalSpacing(12)
        table.setVerticalSpacing(5)
        table.setColumnMinimumWidth(4,12)
        for i,(key,caption) in enumerate(LABELS.items()):
            col=5*(i//5)
            if i%5==0:
                for j,text in enumerate(('内容','已载','导出','总数')):
                    head=plain_label(text)
                    style=head.font()
                    style.setBold(True)
                    head.setFont(style)
                    table.addWidget(head,0,col+j)
            count=data['counts'][key]
            for j,value in enumerate((caption,count['loaded'],count['exported'],count['total'])):
                cell=plain_label(str(value) if value is not None else '未知')
                cell.setWordWrap(False)
                table.addWidget(cell,i%5+1,col+j)
        layout.addLayout(table)
        self.share=QCheckBox('分享脱敏 · 替换标识，移除批注正文、坐标和截图')
        layout.addWidget(self.share)
        self.summary=plain_label()
        layout.addWidget(self.summary)
        self.picture=QLabel()
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setPixmap(QPixmap.fromImage(image).scaled(460,142,Qt.AspectRatioMode.KeepAspectRatio,
                                                               Qt.TransformationMode.SmoothTransformation))
        layout.addWidget(self.picture)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText('保存…')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.data=data
        self.share.toggled.connect(self.update_preview)
        self.update_preview(False)

    def update_preview(self,sharing):
        self.picture.setVisible(not sharing)
        self.layout().activate()
        self.adjustSize()
        notes=self.data['items']['notes']
        if sharing:
            text=(f"工程与文档标识已移除，设计替换为 version-1。{len(notes)} 条批注只保留匿名记录。"
                  "仅导出脱敏 JSON，保留问题分类代号、测量值和计数，不包含截图。")
        else:
            h=self.data['board']
            first=notes[0]['text'][:55] if notes else '无'
            text=(f"本地原始包含项目 {h.get('project_id')}、文档 {h.get('document_id')} 及原始截图。"
                  f"保留 {len(notes)} 条批注和当前视图详情，首条批注为 {first}。请勿直接对外分享。")
        self.summary.setText(text)


class ReviewExport:
    def __init__(self,studio):
        self.studio=studio
        self.page=studio.page
        self.token=None
        self.progress=None
        self.pages=None

    def valid(self,token):
        return (bool(token) and token==self.token and self.page.epoch==self.epoch
                and self.page.canvas.loaded and not self.page._pending
                and self.snapshot['scope']==scope(self.studio)
                and self.snapshot['board']['source_fingerprint']==self.page._header.get('source_fingerprint'))

    def cancel(self,message='已取消导出。'):
        if not self.token:
            return
        self.token=None
        if self.pages:
            self.pages.cancelled=True
        self.hide_progress()
        self.pages=self.snapshot=self.image=None
        if message:
            self.page.feedback.setText(message)

    def hide_progress(self):
        if self.progress:
            self.progress.hide()
            self.progress.deleteLater()
            self.progress=None

    def start(self,full):
        page=self.page
        if not page._header or not page.canvas.loaded or page._pending:
            page.feedback.setText('请在板面加载完成后导出。')
            return
        if full and not page.connected:
            page.feedback.setText('完整审阅需要本地后台，当前仍可导出画布快照。')
            return
        self.cancel()
        self.epoch=page.epoch
        self.snapshot=snapshot(self.studio)
        self.image=page.canvas.thumbnail(1600).copy()
        self.token=uuid4().hex
        if not full:
            self.save(self.token)
            return
        self.pages=ReviewPages(self.snapshot['scope'],page._header['source_fingerprint'])
        self.progress=QProgressDialog('准备核对审阅范围…','取消',0,0,page)
        self.progress.setWindowTitle('完整审阅包')
        self.progress.setMinimumDuration(0)
        self.progress.canceled.connect(self.cancel)
        self.progress.show()
        self.advance(self.token)

    def advance(self,token):
        if token!=self.token:
            return
        if not self.valid(token):
            self.cancel('画板或比较基线已切换，导出已停止。')
            return
        request=self.pages.request()
        if not request:
            self.hide_progress()
            self.save(token)
            return
        section=request['section']
        self.progress.setLabelText(f"核对{LABELS[section]} · 已读取 {request['offset']} 条")
        self.studio.send('review_page','export_page',export_id=token,**request)

    def response(self,data,p):
        token=p.get('export_id')
        if not self.token or self.token!=token:
            return
        try:
            self.pages.accept(data)
        except (ValueError,KeyError,TypeError) as error:
            self.cancel('导出已停止 · '+str(error))
            return
        QTimer.singleShot(0,self.page,lambda:self.advance(token))

    def save(self,token):
        try:
            data=package(self.snapshot,self.pages)
            preview=Preview(self.page,data,self.image)
            try:
                if not preview.exec() or not self.valid(token):
                    return
                sharing=preview.share.isChecked()
            finally:
                preview.deleteLater()
            name='board-review' if self.pages else 'board-snapshot'
            name+=('-shared.zip' if sharing else '.zip')
            file,_=QFileDialog.getSaveFileName(self.page,'保存本地审阅文件',name,'ZIP 文件 (*.zip)')
            if not file or not self.valid(token):
                return
            buf=QBuffer()
            if sharing:
                data=redacted(data)
            else:
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                if not self.image.save(buf,'PNG'):
                    raise ValueError('无法导出截图')
            write_archive(file,data,bytes(buf.data()),lambda:self.valid(token))
            self.page.feedback.setText('已导出'+('脱敏' if sharing else '本地')+('完整审阅包。' if self.pages else '画布快照。'))
        except (OSError,ValueError,KeyError,TypeError) as error:
            self.page.feedback.setText('未导出 · '+str(error)[:120])
        finally:
            if token==self.token:
                self.cancel(None)
