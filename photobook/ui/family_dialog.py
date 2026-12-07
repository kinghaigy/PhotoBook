"""Reusable Family birthdate editor widget and settings dialog for automatic photo ages."""

from __future__ import annotations

from datetime import date

from PyQt6.QtCore import QDate, QEvent, Qt, QTimer
from PyQt6.QtWidgets import (
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from ..models.album import FamilyMember, calculate_age_label
from .theme import theme_icon


class FamilyMembersEditor(QWidget):
    """Editable list of family members with birthdates for EXIF age captions."""

    def __init__(self, people: list[FamilyMember] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._row_ids: list[str] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # Quick add row
        add_row = QHBoxLayout()
        add_row.setSpacing(6)

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("Name (e.g. Emma, Noah, Biscuit)")
        add_row.addWidget(self.name_input, 2)

        self.dob_input = QDateEdit()
        self.dob_input.setDisplayFormat("yyyy-MM-dd")
        self.dob_input.setCalendarPopup(True)
        self.dob_input.setDate(QDate(date.today().year - 3, 1, 1))
        self.dob_input.setMinimumWidth(124)
        add_row.addWidget(self.dob_input)

        self.add_btn = QPushButton(theme_icon("list-add"), "Add")
        self.add_btn.setAutoDefault(False)
        self.add_btn.setDefault(False)
        self.add_btn.clicked.connect(self._add_from_inputs)
        add_row.addWidget(self.add_btn)
        layout.addLayout(add_row)

        # Enter in Name or Birthdate adds immediately and refocuses Name (never closes dialog)
        self.name_input.installEventFilter(self)
        self.dob_input.installEventFilter(self)

        # Table of members
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Name", "Birthdate", "Age Today"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(120)
        layout.addWidget(self.table, 1)

        footer = QHBoxLayout()
        hint = QLabel("Press Enter in Name or Birthdate to add quickly. Ages are calculated from each photo's EXIF date.")
        hint.setObjectName("MutedLabel")
        hint.setWordWrap(True)
        footer.addWidget(hint, 1)

        remove_btn = QPushButton(theme_icon("list-remove"), "Remove Selected")
        remove_btn.setAutoDefault(False)
        remove_btn.setDefault(False)
        remove_btn.clicked.connect(self._remove_selected)
        footer.addWidget(remove_btn)
        layout.addLayout(footer)

        if people:
            for member in people:
                self.add_member_row(member)

    def eventFilter(self, obj, event) -> bool:
        if obj in (self.name_input, self.dob_input) and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._add_from_inputs()
                return True
        return super().eventFilter(obj, event)

    def _add_from_inputs(self) -> None:
        name = self.name_input.text().strip()
        if not name:
            self.name_input.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        dob_str = self.dob_input.date().toString("yyyy-MM-dd")
        member = FamilyMember(name=name, birthdate=dob_str)
        self.add_member_row(member)
        self.name_input.clear()
        self.name_input.setFocus(Qt.FocusReason.OtherFocusReason)
        QTimer.singleShot(0, self.name_input.setFocus)

    def add_member_row(self, member: FamilyMember) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self._row_ids.append(member.id)

        name_edit = QLineEdit(member.name)
        name_edit.setFrame(False)
        self.table.setCellWidget(row, 0, name_edit)

        dob_edit = QDateEdit()
        dob_edit.setDisplayFormat("yyyy-MM-dd")
        dob_edit.setCalendarPopup(True)
        qdate = QDate.fromString(member.birthdate[:10], "yyyy-MM-dd")
        dob_edit.setDate(qdate if qdate.isValid() else QDate.currentDate())
        self.table.setCellWidget(row, 1, dob_edit)

        age_lbl = QLabel()
        age_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        age_lbl.setObjectName("MutedLabel")
        self.table.setCellWidget(row, 2, age_lbl)

        def refresh_age(d: QDate, lbl: QLabel = age_lbl) -> None:
            today_iso = date.today().isoformat()
            age = calculate_age_label(d.toString("yyyy-MM-dd"), today_iso)
            lbl.setText(age or "Future")

        dob_edit.dateChanged.connect(refresh_age)
        refresh_age(dob_edit.date())

    def _remove_selected(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < self.table.rowCount():
            self.table.removeRow(row)
            self._row_ids.pop(row)

    def set_members(self, people: list[FamilyMember]) -> None:
        self.table.setRowCount(0)
        self._row_ids.clear()
        for member in people:
            self.add_member_row(member.clone())

    def members(self) -> list[FamilyMember]:
        result: list[FamilyMember] = []
        for row in range(self.table.rowCount()):
            name_w = self.table.cellWidget(row, 0)
            dob_w = self.table.cellWidget(row, 1)
            name = name_w.text().strip() if isinstance(name_w, QLineEdit) else ""
            if not name:
                continue
            dob = dob_w.date().toString("yyyy-MM-dd") if isinstance(dob_w, QDateEdit) else ""
            member_id = self._row_ids[row] if row < len(self._row_ids) else FamilyMember(name=name, birthdate=dob).id
            result.append(FamilyMember(id=member_id, name=name, birthdate=dob))
        return result


class FamilyDialog(QDialog):
    """Settings dialog to add/edit family birthdates stored in PhotoBook.json."""

    def __init__(self, people: list[FamilyMember], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Family — Birthdates & Ages")
        self.setMinimumSize(540, 380)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        hdr = QLabel("Family")
        hdr.setObjectName("HeroTitle")
        layout.addWidget(hdr)

        sub = QLabel(
            "Add birthdates for family members. Hover over any photo in the Book Designer "
            "to check who appears in it and automatically display their age on the photo date."
        )
        sub.setObjectName("MutedLabel")
        sub.setWordWrap(True)
        layout.addWidget(sub)

        self.editor = FamilyMembersEditor(people)
        layout.addWidget(self.editor, 1)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        for btn in btns.buttons():
            btn.setAutoDefault(False)
            btn.setDefault(False)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

        self.editor.name_input.setFocus()

    def result_members(self) -> list[FamilyMember]:
        return self.editor.members()
