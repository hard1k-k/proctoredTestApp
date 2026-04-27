import csv
import ctypes
import json
import os
import random
import re
import smtplib
import string
import threading
import time
import tkinter as tk
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from tkinter import messagebox, ttk

import cv2
import numpy as np
import sv_ttk
from PIL import Image, ImageTk


APP_TITLE = "Exam App Interface"
WINDOW_SIZE = "1100x700"
EXAM_DURATION_MINUTES = 10
CAPTURE_DEVICE_INDEX = 0
PROCTOR_CHECK_INTERVAL_MS = 1500

SMTP_CONFIG = {
    "host": "smtp.gmail.com",
    "port": 587,
    "sender_email": "testalerts1705@gmail.com",
    "sender_password": "gcbi pqid ollk ykyb",
    "receiver_email": "hardikkathuria837@gmail.com",
}

BASE_DIR = Path(__file__).resolve().parent
TESTS_DIR = BASE_DIR / "tests"
SUBMISSIONS_DIR = BASE_DIR / "submissions"


def ensure_tests_dir():
    TESTS_DIR.mkdir(parents=True, exist_ok=True)


def ensure_submissions_dir():
    SUBMISSIONS_DIR.mkdir(parents=True, exist_ok=True)


def generate_test_code(length=6):
    ensure_tests_dir()
    alphabet = string.ascii_uppercase + string.digits
    while True:
        code = "".join(random.choice(alphabet) for _ in range(length))
        if not (TESTS_DIR / f"{code}.json").exists():
            return code


def save_test(test_data):
    ensure_tests_dir()
    code = test_data.get("code") or generate_test_code()
    payload = dict(test_data)
    payload["code"] = code
    payload["created_at"] = datetime.now().isoformat(timespec="seconds")

    with open(TESTS_DIR / f"{code}.json", "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)

    return code


def load_test(code):
    ensure_tests_dir()
    file_path = TESTS_DIR / f"{code.strip().upper()}.json"
    if not file_path.exists():
        return None

    with open(file_path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def save_submission(submission_data):
    ensure_submissions_dir()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    test_code = submission_data.get("test_code", "TEST")
    student_name = submission_data.get("student_name", "student").replace(" ", "_")
    file_path = SUBMISSIONS_DIR / f"{test_code}_{student_name}_{timestamp}.json"

    with open(file_path, "w", encoding="utf-8") as handle:
        json.dump(submission_data, handle, indent=2)

    return file_path


def append_submission_csv(submission_data):
    ensure_submissions_dir()
    csv_path = SUBMISSIONS_DIR / "results.csv"
    file_exists = csv_path.exists()

    row = {
        "submitted_at": submission_data.get("submitted_at", ""),
        "test_code": submission_data.get("test_code", ""),
        "test_title": submission_data.get("exam_title", ""),
        "teacher_name": submission_data.get("teacher_name", ""),
        "teacher_email": submission_data.get("teacher_email", ""),
        "student_name": submission_data.get("student_name", ""),
        "student_email": submission_data.get("student_email", ""),
        "score": submission_data.get("score", 0),
        "total_questions": submission_data.get("total_questions", 0),
        "suspicion_score": submission_data.get("suspicion_score", 0),
        "no_face_count": submission_data.get("no_face_count", 0),
        "window_change_count": submission_data.get("window_change_count", 0),
        "warning_count": len(submission_data.get("warnings", [])),
    }

    with open(csv_path, "a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(row.keys()))
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)

    return csv_path


class EmailService:
    def __init__(self, config):
        self.config = config

    def send_exam_summary(
        self,
        exam_title,
        student_name,
        student_email,
        score,
        total_questions,
        warnings,
        receiver_email=None,
        teacher_name="Teacher",
        test_code="",
        question_results=None,
        suspicion_score=0,
        no_face_count=0,
        window_change_count=0,
    ):
        final_receiver = receiver_email or self.config["receiver_email"]
        message = MIMEMultipart()
        message["From"] = self.config["sender_email"]
        message["To"] = final_receiver
        message["Subject"] = f"Exam Submission Summary - {exam_title} - {student_name}"

        warning_lines = "\n".join(f"- {item}" for item in warnings) if warnings else "- No warnings recorded"
        result_lines = []
        for index, item in enumerate(question_results or [], start=1):
            result_lines.append(
                f"{index}. {item['question']}\n"
                f"   Selected: {item['selected']}\n"
                f"   Correct: {item['correct']}\n"
            )
        detailed_results = "\n".join(result_lines) if result_lines else "No detailed responses available."

        body = (
            f"Teacher: {teacher_name}\n"
            f"Test Code: {test_code}\n"
            f"Exam Title: {exam_title}\n"
            f"Student Name: {student_name}\n"
            f"Student Email: {student_email}\n"
            f"Score: {score}/{total_questions}\n\n"
            f"Suspicion Score: {suspicion_score}%\n"
            f"No Face Count: {no_face_count}\n"
            f"Window Change Count: {window_change_count}\n\n"
            f"Responses:\n{detailed_results}\n\n"
            f"Proctoring Notes:\n{warning_lines}\n"
        )

        message.attach(MIMEText(body, "plain"))

        try:
            with smtplib.SMTP(self.config["host"], self.config["port"]) as server:
                server.starttls()
                server.login(self.config["sender_email"], self.config["sender_password"])
                server.sendmail(
                    self.config["sender_email"],
                    final_receiver,
                    message.as_string(),
                )
        except smtplib.SMTPAuthenticationError as exc:
            raise RuntimeError("SMTP login failed. Check the sender email and app password.") from exc
        except smtplib.SMTPRecipientsRefused as exc:
            raise RuntimeError("Receiver email was rejected by the SMTP server.") from exc
        except smtplib.SMTPSenderRefused as exc:
            raise RuntimeError("Sender email was rejected by the SMTP server.") from exc
        except smtplib.SMTPDataError as exc:
            raise RuntimeError("SMTP server rejected the message content. Check the configured email addresses.") from exc
        except smtplib.SMTPException as exc:
            raise RuntimeError("Email could not be sent because the SMTP settings are invalid or incomplete.") from exc


class ProctorMonitor:
    def __init__(self, camera_index, check_interval_ms=1500):
        self.camera_index = camera_index
        self.check_interval = check_interval_ms / 1000.0
        self.preview_interval = 0.08
        self.face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        self.cap = None
        self.running = False
        self.thread = None
        self.status_callback = None
        self.frame_callback = None
        self.last_result = {
            "status": "Camera starting",
            "detail_text": "Presence unavailable",
            "badge_text": "Starting",
        }

    def set_status_callback(self, callback):
        self.status_callback = callback

    def set_frame_callback(self, callback):
        self.frame_callback = callback

    def start(self):
        if self.running:
            return

        self.cap = cv2.VideoCapture(self.camera_index)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        self.running = True
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1.0)
        if self.cap is not None:
            self.cap.release()
            self.cap = None

    def _emit_status(self, status):
        if self.status_callback:
            self.status_callback(status)

    def _emit_frame(self, frame_rgb, detail_text):
        if self.frame_callback:
            self.frame_callback(frame_rgb, detail_text)

    def _run_loop(self):
        if self.cap is None or not self.cap.isOpened():
            self._emit_status("Camera could not be opened")
            self.running = False
            return

        last_analysis_time = 0.0
        while self.running:
            ok, frame = self.cap.read()
            if not ok:
                self._emit_status("Unable to read from camera")
                time.sleep(self.preview_interval)
                continue

            current_time = time.time()
            if current_time - last_analysis_time >= self.check_interval:
                try:
                    result = self._analyze_frame(frame)
                except Exception:
                    result = {
                        "status": "Face presence check unavailable",
                        "detail_text": "Presence unavailable",
                        "badge_text": "Unavailable",
                    }
                self.last_result = result
                last_analysis_time = current_time
                self._emit_status(result["status"])

            preview_frame = self._build_preview_frame(
                frame,
                banner=self.last_result.get("banner"),
                badge_text=self.last_result.get("badge_text"),
                boxes=self.last_result.get("boxes"),
            )
            self._emit_frame(preview_frame, self.last_result["detail_text"])
            time.sleep(self.preview_interval)

    def _analyze_frame(self, frame):
        if frame is None or frame.size == 0:
            return {
                "status": "Unable to read from camera",
                "detail_text": "Presence unavailable",
                "badge_text": "No Camera",
            }

        gray = self._prepare_gray_frame(frame)
        faces = self.face_cascade.detectMultiScale(
            gray,
            scaleFactor=1.2,
            minNeighbors=5,
            minSize=(90, 90),
        )

        if len(faces) == 0:
            return {
                "status": "Warning: no face detected",
                "detail_text": "No face present",
                "banner": "No face detected",
                "badge_text": "No Face",
            }

        if len(faces) > 1:
            return {
                "status": "Warning: multiple faces detected",
                "detail_text": f"{len(faces)} faces detected",
                "banner": "Multiple faces detected",
                "badge_text": "Multiple Faces",
                "boxes": [(face_box, (0, 140, 255)) for face_box in faces],
            }

        face_box = faces[0]
        return {
            "status": "Face present",
            "detail_text": "1 face detected",
            "badge_text": "Face Present",
            "boxes": [(face_box, (0, 255, 0))],
        }

    def _prepare_gray_frame(self, frame):
        if frame.dtype != np.uint8:
            frame = cv2.convertScaleAbs(frame)

        if frame.ndim == 2:
            return np.ascontiguousarray(frame.astype(np.uint8))
        if frame.ndim != 3:
            raise RuntimeError(f"Unsupported camera frame shape: {frame.shape}")

        channels = frame.shape[2]
        if channels == 1:
            return np.ascontiguousarray(frame[:, :, 0].astype(np.uint8))
        if channels == 3:
            return np.ascontiguousarray(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.uint8))
        if channels == 4:
            return np.ascontiguousarray(cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY).astype(np.uint8))
        raise RuntimeError(f"Unsupported camera frame channels: {channels}")

    def _draw_face_box(self, frame, face, color):
        left, top, width, height = face
        right = left + width
        bottom = top + height
        cv2.rectangle(frame, (left, top), (right, bottom), color, 2)

    def _build_preview_frame(self, frame, banner=None, badge_text=None, boxes=None):
        if frame is None or getattr(frame, "size", 0) == 0:
            preview = np.zeros((240, 320, 3), dtype=np.uint8)
            cv2.putText(preview, "No camera frame", (70, 120), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (220, 220, 220), 2)
        else:
            preview = frame.copy()

        if boxes:
            for face_box, color in boxes:
                self._draw_face_box(preview, face_box, color)

        if banner:
            cv2.putText(preview, banner, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 200, 255), 2, cv2.LINE_AA)

        if badge_text:
            self._draw_badge(preview, badge_text)

        return cv2.cvtColor(preview, cv2.COLOR_BGR2RGB)

    def _draw_badge(self, frame, badge_text):
        font = cv2.FONT_HERSHEY_SIMPLEX
        scale = 0.55
        thickness = 2
        (text_width, text_height), _ = cv2.getTextSize(badge_text, font, scale, thickness)
        padding_x = 12
        padding_y = 10
        box_width = text_width + padding_x * 2
        box_height = text_height + padding_y * 2
        x2 = frame.shape[1] - 14
        y1 = 12
        x1 = max(x2 - box_width, 10)
        y2 = y1 + box_height
        cv2.rectangle(frame, (x1, y1), (x2, y2), (20, 20, 20), -1)
        cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 200, 255), 2)
        text_x = x1 + padding_x
        text_y = y1 + padding_y + text_height
        cv2.putText(frame, badge_text, (int(text_x), int(text_y)), font, scale, (255, 255, 255), thickness, cv2.LINE_AA)


class ExamApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry(WINDOW_SIZE)
        self.minsize(1000, 650)
        sv_ttk.set_theme("dark")

        self.current_mode = "home"
        self.current_test = None
        self.answer_vars = []
        self.teacher_question_rows = []
        self.preview_photo = None

        self.student_name_var = tk.StringVar()
        self.student_email_var = tk.StringVar()
        self.student_test_code_var = tk.StringVar()

        self.teacher_name_var = tk.StringVar()
        self.teacher_email_var = tk.StringVar()
        self.teacher_test_title_var = tk.StringVar()
        self.teacher_duration_var = tk.StringVar(value=str(EXAM_DURATION_MINUTES))
        self.created_test_code_var = tk.StringVar(value="No test created yet")

        self.timer_var = tk.StringVar(value=self._format_seconds(EXAM_DURATION_MINUTES * 60))
        self.status_var = tk.StringVar(value="Choose Teacher or Student to begin")
        self.proctor_var = tk.StringVar(value="Proctor inactive")
        self.face_presence_var = tk.StringVar(value="Presence unavailable")
        self.current_test_var = tk.StringVar(value="No test loaded")
        self.window_count_var = tk.StringVar(value="0")
        self.no_face_count_var = tk.StringVar(value="0")
        self.suspicion_score_var = tk.StringVar(value="0%")
        self.suspicion_progress_var = tk.IntVar(value=0)

        self.warning_history = []
        self.email_service = EmailService(SMTP_CONFIG)
        self.proctor = None
        self.time_left_seconds = EXAM_DURATION_MINUTES * 60
        self.timer_job = None
        self.window_monitor_job = None
        self.exam_started = False
        self.exam_submitted = False
        self.exam_window_handle = None
        self.window_change_count = 0
        self.no_face_count = 0
        self.window_warning_active = False
        self.process_id = os.getpid()
        self.user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") and hasattr(ctypes.windll, "user32") else None
        self.kernel32 = ctypes.windll.kernel32 if hasattr(ctypes, "windll") and hasattr(ctypes.windll, "kernel32") else None

        self._build_layout()
        self._ensure_teacher_rows()
        self._render_main_content()

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<FocusOut>", self._on_focus_out_event)

    def _build_layout(self):
        outer_frame = ttk.Frame(self)
        outer_frame.pack(fill="both", expand=True)
        outer_frame.columnconfigure(0, weight=1)
        outer_frame.rowconfigure(0, weight=1)

        self.page_canvas = tk.Canvas(outer_frame, highlightthickness=0, borderwidth=0)
        self.page_canvas.grid(row=0, column=0, sticky="nsew")

        page_scrollbar = ttk.Scrollbar(outer_frame, orient="vertical", command=self.page_canvas.yview)
        page_scrollbar.grid(row=0, column=1, sticky="ns")
        self.page_canvas.configure(yscrollcommand=page_scrollbar.set)

        container = ttk.Frame(self.page_canvas, padding=20)
        container.columnconfigure(0, weight=2)
        container.columnconfigure(1, weight=1)

        self.page_window = self.page_canvas.create_window((0, 0), window=container, anchor="nw")
        container.bind("<Configure>", self._on_page_container_configure)
        self.page_canvas.bind("<Configure>", self._on_page_canvas_configure)
        self._bind_mousewheel(self.page_canvas)

        self.main_panel = ttk.Frame(container, padding=18)
        self.main_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 14))

        self.side_panel = ttk.Frame(container, padding=18)
        self.side_panel.grid(row=0, column=1, sticky="nsew")

        self._build_main_shell()
        self._build_side_panel()

    def _build_main_shell(self):
        ttk.Label(self.main_panel, text=APP_TITLE, font=("Segoe UI", 22, "bold")).pack(anchor="w")
        ttk.Label(
            self.main_panel,
            text="Teacher creates a test and shares a code. Student enters the code and starts the test when ready.",
            font=("Segoe UI", 10),
            wraplength=760,
            justify="left",
        ).pack(anchor="w", pady=(4, 16))

        nav_frame = ttk.Frame(self.main_panel)
        nav_frame.pack(fill="x", pady=(0, 16))

        self.home_button = ttk.Button(nav_frame, text="Home", command=lambda: self._set_mode("home"))
        self.home_button.pack(side="left")

        self.teacher_button = ttk.Button(nav_frame, text="Teacher", command=lambda: self._set_mode("teacher"))
        self.teacher_button.pack(side="left", padx=(10, 0))

        self.student_button = ttk.Button(nav_frame, text="Student", command=lambda: self._set_mode("student"))
        self.student_button.pack(side="left", padx=(10, 0))

        self.main_content = ttk.Frame(self.main_panel)
        self.main_content.pack(fill="both", expand=True)

    def _build_side_panel(self):
        overview = ttk.LabelFrame(self.side_panel, text="Overview", padding=16)
        overview.pack(fill="x", pady=(0, 16))

        ttk.Label(overview, text="Current Test", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(overview, textvariable=self.current_test_var, wraplength=260, justify="left").pack(anchor="w", pady=(4, 14))

        ttk.Label(overview, text="Timer", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(overview, textvariable=self.timer_var, font=("Segoe UI", 20, "bold")).pack(anchor="w", pady=(4, 14))

        ttk.Label(overview, text="Exam Status", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(overview, textvariable=self.status_var, wraplength=260, justify="left").pack(anchor="w", pady=(4, 14))

        ttk.Label(overview, text="Proctor Status", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(overview, textvariable=self.proctor_var, wraplength=260, justify="left").pack(anchor="w", pady=(4, 14))

        ttk.Label(overview, text="Face Presence", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(overview, textvariable=self.face_presence_var, wraplength=260, justify="left").pack(anchor="w", pady=(4, 14))

        ttk.Label(overview, text="Window Changes", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(overview, textvariable=self.window_count_var).pack(anchor="w", pady=(4, 14))

        ttk.Label(overview, text="No Face Events", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(overview, textvariable=self.no_face_count_var).pack(anchor="w", pady=(4, 14))

        ttk.Label(overview, text="Suspicion Score", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(overview, textvariable=self.suspicion_score_var).pack(anchor="w", pady=(4, 6))
        ttk.Progressbar(overview, maximum=100, variable=self.suspicion_progress_var).pack(fill="x")

        preview_frame = ttk.LabelFrame(self.side_panel, text="Webcam Feed", padding=10)
        preview_frame.pack(fill="x", pady=(0, 16))
        preview_frame.pack_propagate(False)
        preview_frame.configure(height=285)

        self.preview_label = ttk.Label(preview_frame, text="Camera preview will appear here.", anchor="center")
        self.preview_label.pack(fill="both", expand=True)

        self.warning_box = tk.Text(self.side_panel, height=10, wrap="word", font=("Consolas", 9))
        self.warning_box.pack(fill="both", expand=True)
        self.warning_box.insert("1.0", "Warnings and window-change notes will appear here.\n")
        self.warning_box.config(state="disabled")

    def _render_main_content(self):
        for child in self.main_content.winfo_children():
            child.destroy()

        self._update_nav_buttons()

        if self.current_mode == "home":
            self._build_home_view()
        elif self.current_mode == "teacher":
            self._build_teacher_view()
        else:
            self._build_student_view()

    def _build_home_view(self):
        intro = ttk.LabelFrame(self.main_content, text="Choose Mode", padding=18)
        intro.pack(fill="x")

        ttk.Label(
            intro,
            text="Use Teacher mode to build a test and get a shareable code. Use Student mode to join a test with that code.",
            wraplength=700,
            justify="left",
        ).pack(anchor="w", pady=(0, 16))

        ttk.Button(intro, text="Open Teacher Creator", command=lambda: self._set_mode("teacher")).pack(anchor="w")
        ttk.Button(intro, text="Open Student Join Screen", command=lambda: self._set_mode("student")).pack(anchor="w", pady=(10, 0))

    def _build_teacher_view(self):
        teacher_frame = ttk.LabelFrame(self.main_content, text="Teacher Test Creator", padding=18)
        teacher_frame.pack(fill="both", expand=True)
        teacher_frame.columnconfigure(1, weight=1)

        ttk.Label(teacher_frame, text="Teacher Name").grid(row=0, column=0, sticky="w", padx=(0, 12), pady=8)
        ttk.Entry(teacher_frame, textvariable=self.teacher_name_var).grid(row=0, column=1, sticky="ew", pady=8)

        ttk.Label(teacher_frame, text="Teacher Email").grid(row=1, column=0, sticky="w", padx=(0, 12), pady=8)
        ttk.Entry(teacher_frame, textvariable=self.teacher_email_var).grid(row=1, column=1, sticky="ew", pady=8)

        ttk.Label(teacher_frame, text="Test Title").grid(row=2, column=0, sticky="w", padx=(0, 12), pady=8)
        ttk.Entry(teacher_frame, textvariable=self.teacher_test_title_var).grid(row=2, column=1, sticky="ew", pady=8)

        ttk.Label(teacher_frame, text="Duration (minutes)").grid(row=3, column=0, sticky="w", padx=(0, 12), pady=8)
        ttk.Entry(teacher_frame, textvariable=self.teacher_duration_var).grid(row=3, column=1, sticky="ew", pady=8)

        actions = ttk.Frame(teacher_frame)
        actions.grid(row=4, column=0, columnspan=2, sticky="w", pady=(12, 8))

        ttk.Button(actions, text="Add Question", command=self._add_teacher_question_row).pack(side="left")
        ttk.Button(actions, text="Remove Last", command=self._remove_teacher_question_row).pack(side="left", padx=(10, 0))
        ttk.Button(actions, text="Save Test", command=self._save_teacher_test).pack(side="left", padx=(10, 0))

        ttk.Label(
            teacher_frame,
            textvariable=self.created_test_code_var,
            font=("Segoe UI", 10, "bold"),
            wraplength=700,
            justify="left",
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(0, 14))

        self.teacher_questions_holder = ttk.Frame(teacher_frame)
        self.teacher_questions_holder.grid(row=6, column=0, columnspan=2, sticky="nsew")

        for row in self.teacher_question_rows:
            self._mount_teacher_question_row(row)

    def _build_student_view(self):
        join_frame = ttk.LabelFrame(self.main_content, text="Student Test Join", padding=18)
        join_frame.pack(fill="x", pady=(0, 16))
        join_frame.columnconfigure(1, weight=1)

        ttk.Label(join_frame, text="Student Name").grid(row=0, column=0, sticky="w", padx=(0, 12), pady=8)
        ttk.Entry(join_frame, textvariable=self.student_name_var).grid(row=0, column=1, sticky="ew", pady=8)

        ttk.Label(join_frame, text="Student Email").grid(row=1, column=0, sticky="w", padx=(0, 12), pady=8)
        ttk.Entry(join_frame, textvariable=self.student_email_var).grid(row=1, column=1, sticky="ew", pady=8)

        ttk.Label(join_frame, text="Test Code").grid(row=2, column=0, sticky="w", padx=(0, 12), pady=8)
        ttk.Entry(join_frame, textvariable=self.student_test_code_var).grid(row=2, column=1, sticky="ew", pady=8)

        join_actions = ttk.Frame(join_frame)
        join_actions.grid(row=3, column=0, columnspan=2, sticky="w", pady=(12, 0))
        ttk.Button(join_actions, text="Load Test", command=self._load_student_test).pack(side="left")
        ttk.Button(join_actions, text="Clear Test", command=self._clear_student_test).pack(side="left", padx=(10, 0))

        exam_frame = ttk.LabelFrame(self.main_content, text="Student Exam", padding=18)
        exam_frame.pack(fill="both", expand=True)

        if not self.current_test:
            ttk.Label(
                exam_frame,
                text="Enter a valid test code to load a teacher-created test.",
                wraplength=700,
                justify="left",
            ).pack(anchor="w")
            return

        ttk.Label(exam_frame, text=f"Title: {self.current_test['title']}", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(
            exam_frame,
            text=(
                f"Teacher: {self.current_test['teacher_name']}\n"
                f"Teacher Email: {self.current_test['teacher_email']}\n"
                f"Test Code: {self.current_test['code']}\n"
                f"Duration: {self.current_test['duration_minutes']} minutes\n"
                f"Questions: {len(self.current_test['questions'])}"
            ),
            wraplength=700,
            justify="left",
        ).pack(anchor="w", pady=(8, 16))

        if not self.exam_started:
            ttk.Label(
                exam_frame,
                text="Questions will appear only after you press Start Test.",
                wraplength=700,
                justify="left",
            ).pack(anchor="w", pady=(0, 14))
            ttk.Button(exam_frame, text="Start Test", command=self.start_exam).pack(anchor="w")
            return

        ttk.Label(
            exam_frame,
            text="Answer the questions below, then submit when finished.",
            wraplength=700,
            justify="left",
        ).pack(anchor="w", pady=(0, 14))

        self.answer_vars = []
        for index, question in enumerate(self.current_test["questions"], start=1):
            answer_var = tk.StringVar(value="")
            self.answer_vars.append(answer_var)

            block = ttk.LabelFrame(exam_frame, text=f"Question {index}", padding=14)
            block.pack(fill="x", pady=8)

            ttk.Label(block, text=question["question"], wraplength=700, justify="left", font=("Segoe UI", 10, "bold")).pack(anchor="w")
            for option in question["options"]:
                ttk.Radiobutton(block, text=option, value=option, variable=answer_var).pack(anchor="w", pady=2)

        ttk.Button(exam_frame, text="Submit Test", command=self.submit_exam).pack(anchor="w", pady=(16, 0))

    def _ensure_teacher_rows(self):
        if self.teacher_question_rows:
            return
        for _ in range(3):
            self._add_teacher_question_row(initializing=True)

    def _add_teacher_question_row(self, initializing=False):
        row = {
            "question_var": tk.StringVar(),
            "option_vars": [tk.StringVar() for _ in range(4)],
            "answer_var": tk.StringVar(value="1"),
            "frame": None,
        }
        self.teacher_question_rows.append(row)
        if hasattr(self, "teacher_questions_holder") and self.teacher_questions_holder.winfo_exists():
            self._mount_teacher_question_row(row)
        if not initializing and self.current_mode == "teacher":
            self.status_var.set("Added a new question slot")

    def _remove_teacher_question_row(self):
        if len(self.teacher_question_rows) <= 1:
            messagebox.showwarning("Minimum Questions", "Keep at least one question in the test creator.")
            return

        row = self.teacher_question_rows.pop()
        if row["frame"] is not None and row["frame"].winfo_exists():
            row["frame"].destroy()

    def _mount_teacher_question_row(self, row):
        frame = ttk.LabelFrame(
            self.teacher_questions_holder,
            text=f"Question {self.teacher_question_rows.index(row) + 1}",
            padding=14,
        )
        frame.pack(fill="x", pady=8)
        row["frame"] = frame
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="Question").grid(row=0, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Entry(frame, textvariable=row["question_var"]).grid(row=0, column=1, sticky="ew", pady=6)

        for option_index, option_var in enumerate(row["option_vars"], start=1):
            ttk.Label(frame, text=f"Option {option_index}").grid(row=option_index, column=0, sticky="w", padx=(0, 12), pady=6)
            ttk.Entry(frame, textvariable=option_var).grid(row=option_index, column=1, sticky="ew", pady=6)

        ttk.Label(frame, text="Correct Option").grid(row=5, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Combobox(
            frame,
            textvariable=row["answer_var"],
            values=["1", "2", "3", "4"],
            state="readonly",
            width=8,
        ).grid(row=5, column=1, sticky="w", pady=6)

    def _save_teacher_test(self):
        teacher_name = self.teacher_name_var.get().strip()
        teacher_email = self.teacher_email_var.get().strip()
        title = self.teacher_test_title_var.get().strip()
        duration_text = self.teacher_duration_var.get().strip()

        if not teacher_name or not teacher_email or not title:
            messagebox.showwarning("Missing Details", "Enter the teacher name, teacher email, and test title.")
            return
        if not self._is_valid_email(teacher_email):
            messagebox.showwarning("Invalid Email", "Enter a valid teacher email address.")
            return

        try:
            duration_minutes = int(duration_text)
            if duration_minutes <= 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Invalid Duration", "Enter a valid positive number of minutes.")
            return

        questions = []
        for row in self.teacher_question_rows:
            question_text = row["question_var"].get().strip()
            options = [item.get().strip() for item in row["option_vars"] if item.get().strip()]
            answer_index = int(row["answer_var"].get()) - 1

            if not question_text and not options:
                continue
            if not question_text or len(options) < 2:
                messagebox.showwarning("Incomplete Question", "Each saved question needs text and at least two options.")
                return
            if answer_index >= len(options):
                messagebox.showwarning("Correct Answer Missing", "The selected correct option must contain text.")
                return

            questions.append(
                {
                    "question": question_text,
                    "options": options,
                    "answer": options[answer_index],
                }
            )

        if not questions:
            messagebox.showwarning("No Questions", "Add at least one complete question before saving the test.")
            return

        code = save_test(
            {
                "teacher_name": teacher_name,
                "teacher_email": teacher_email,
                "title": title,
                "duration_minutes": duration_minutes,
                "questions": questions,
            }
        )

        self.created_test_code_var.set(
            f"Test saved. Share this code with students: {code}\n"
            f"Submissions will be sent to: {teacher_email}"
        )
        self.status_var.set(f"Teacher test created: {title}")

    def _load_student_test(self):
        code = self.student_test_code_var.get().strip().upper()
        if not code:
            messagebox.showwarning("Missing Code", "Enter the test code shared by the teacher.")
            return

        loaded_test = load_test(code)
        if loaded_test is None:
            messagebox.showerror("Test Not Found", f"No test exists for code {code}.")
            return

        self.current_test = loaded_test
        self.exam_started = False
        self.exam_submitted = False
        self.answer_vars = []
        self.no_face_count = 0
        self.window_change_count = 0
        self.no_face_count_var.set("0")
        self.window_count_var.set("0")
        self._update_suspicion_score()
        self.time_left_seconds = int(self.current_test["duration_minutes"]) * 60
        self.timer_var.set(self._format_seconds(self.time_left_seconds))
        self.current_test_var.set(f"{self.current_test['title']} ({self.current_test['code']})")
        self.status_var.set("Test loaded. Press Start Test when ready.")
        self.proctor_var.set("Proctor inactive")
        self.face_presence_var.set("Presence unavailable")
        self._clear_preview()
        self._render_main_content()

    def _clear_student_test(self):
        if self.exam_started:
            messagebox.showwarning("Exam Running", "Submit the current test before clearing it.")
            return

        self.current_test = None
        self.student_test_code_var.set("")
        self.current_test_var.set("No test loaded")
        self.no_face_count = 0
        self.window_change_count = 0
        self.no_face_count_var.set("0")
        self.window_count_var.set("0")
        self._update_suspicion_score()
        self.status_var.set("Choose Teacher or Student to begin")
        self._render_main_content()

    def _set_mode(self, mode):
        if self.exam_started:
            messagebox.showwarning("Exam Running", "Finish or submit the active test before changing screens.")
            return
        self.current_mode = mode
        self._render_main_content()

    def _update_nav_buttons(self):
        nav_state = "disabled" if self.exam_started else "normal"
        self.home_button.config(state=nav_state)
        self.teacher_button.config(state=nav_state)
        self.student_button.config(state=nav_state)

    def start_exam(self):
        if self.exam_started:
            return
        if self.current_mode != "student" or not self.current_test:
            messagebox.showwarning("No Test Loaded", "Load a teacher-created test code first.")
            return
        if not self.student_name_var.get().strip() or not self.student_email_var.get().strip():
            messagebox.showwarning("Missing Details", "Enter the student name and email before starting.")
            return
        if not self._is_valid_email(self.student_email_var.get().strip()):
            messagebox.showwarning("Invalid Email", "Enter a valid student email address.")
            return

        self.exam_started = True
        self.exam_submitted = False
        self.time_left_seconds = int(self.current_test["duration_minutes"]) * 60
        self.timer_var.set(self._format_seconds(self.time_left_seconds))
        self.status_var.set("Exam is in progress")
        self.proctor_var.set("Checking camera feed")
        self.warning_history.clear()
        self.window_change_count = 0
        self.no_face_count = 0
        self.window_count_var.set("0")
        self.no_face_count_var.set("0")
        self._update_suspicion_score()
        self.window_warning_active = False
        self._clear_warning_box()
        self._enter_exam_mode()

        self.proctor = ProctorMonitor(
            camera_index=CAPTURE_DEVICE_INDEX,
            check_interval_ms=PROCTOR_CHECK_INTERVAL_MS,
        )
        self.proctor.set_status_callback(self._handle_proctor_status)
        self.proctor.set_frame_callback(self._handle_proctor_frame)
        self.proctor.start()

        self._render_main_content()
        self._schedule_window_monitor()
        self._tick_timer()

    def submit_exam(self):
        if not self.exam_started or self.exam_submitted or not self.current_test:
            return

        self.exam_submitted = True
        self.exam_started = False

        if self.timer_job is not None:
            self.after_cancel(self.timer_job)
            self.timer_job = None
        if self.window_monitor_job is not None:
            self.after_cancel(self.window_monitor_job)
            self.window_monitor_job = None
        if self.proctor is not None:
            self.proctor.stop()
            self.proctor = None

        question_results = []
        score = 0
        for answer_var, question in zip(self.answer_vars, self.current_test["questions"]):
            selected = answer_var.get() or "No answer selected"
            correct = question["answer"]
            if selected == correct:
                score += 1
            question_results.append(
                {
                    "question": question["question"],
                    "selected": selected,
                    "correct": correct,
                }
            )

        total = len(self.current_test["questions"])
        self.status_var.set(f"Exam submitted. Score: {score}/{total}")
        self.proctor_var.set("Proctor inactive")
        self.face_presence_var.set("Presence unavailable")
        self._clear_preview()
        self._exit_exam_mode()

        suspicion_score = self._calculate_suspicion_score()
        submission_data = {
            "submitted_at": datetime.now().isoformat(timespec="seconds"),
            "test_code": self.current_test["code"],
            "exam_title": self.current_test["title"],
            "teacher_name": self.current_test["teacher_name"],
            "teacher_email": self.current_test["teacher_email"],
            "student_name": self.student_name_var.get().strip(),
            "student_email": self.student_email_var.get().strip(),
            "score": score,
            "total_questions": total,
            "suspicion_score": suspicion_score,
            "no_face_count": self.no_face_count,
            "window_change_count": self.window_change_count,
            "warnings": list(self.warning_history),
            "question_results": question_results,
        }
        result_file = save_submission(submission_data)
        csv_file = append_submission_csv(submission_data)

        try:
            self.email_service.send_exam_summary(
                exam_title=self.current_test["title"],
                student_name=self.student_name_var.get().strip(),
                student_email=self.student_email_var.get().strip(),
                score=score,
                total_questions=total,
                warnings=self.warning_history,
                receiver_email=self.current_test["teacher_email"],
                teacher_name=self.current_test["teacher_name"],
                test_code=self.current_test["code"],
                question_results=question_results,
                suspicion_score=suspicion_score,
                no_face_count=self.no_face_count,
                window_change_count=self.window_change_count,
            )
            email_message = "Submission complete and responses emailed to the teacher."
        except Exception as exc:
            email_message = f"Submission complete, but email failed: {exc}"

        self._render_main_content()
        messagebox.showinfo(
            "Test Submitted",
            f"Score: {score}/{total}\n"
            f"Suspicion Score: {suspicion_score}%\n\n"
            f"{email_message}\n\n"
            f"Saved result file: {result_file.name}\n"
            f"Updated CSV: {csv_file.name}",
        )

    def _tick_timer(self):
        self.timer_var.set(self._format_seconds(self.time_left_seconds))
        if self.time_left_seconds <= 0:
            self.status_var.set("Time is over. Submitting test automatically.")
            self.submit_exam()
            return

        self.time_left_seconds -= 1
        self.timer_job = self.after(1000, self._tick_timer)

    def _handle_proctor_status(self, status):
        self.after(0, lambda: self._update_proctor_ui(status))

    def _handle_proctor_frame(self, frame_rgb, detail_text):
        self.after(0, lambda: self._update_preview_ui(frame_rgb, detail_text))

    def _update_proctor_ui(self, status):
        self.proctor_var.set(status)
        if status == "Warning: no face detected":
            self.no_face_count += 1
            self.no_face_count_var.set(str(self.no_face_count))
            self._update_suspicion_score()
        if status.startswith("Warning:") or status.startswith("Window warning:"):
            if not self.warning_history or self.warning_history[-1] != status:
                self.warning_history.append(status)
                self._append_warning(status)

    def _update_preview_ui(self, frame_rgb, detail_text):
        if frame_rgb is None:
            self.face_presence_var.set("Presence unavailable")
            self._clear_preview()
            return

        image = Image.fromarray(frame_rgb)
        image = image.resize((360, 240))
        self.preview_photo = ImageTk.PhotoImage(image=image)
        self.preview_label.configure(image=self.preview_photo, text="")
        self.face_presence_var.set(detail_text)

    def _clear_preview(self):
        self.preview_photo = None
        self.preview_label.configure(image="", text="Camera preview will appear here.")

    def _append_warning(self, text):
        self.warning_box.config(state="normal")
        self.warning_box.insert("end", f"{text}\n")
        self.warning_box.see("end")
        self.warning_box.config(state="disabled")

    def _clear_warning_box(self):
        self.warning_box.config(state="normal")
        self.warning_box.delete("1.0", "end")
        self.warning_box.insert("1.0", "Warnings and window-change notes will appear here.\n")
        self.warning_box.config(state="disabled")

    def _on_page_container_configure(self, _event):
        self.page_canvas.configure(scrollregion=self.page_canvas.bbox("all"))

    def _on_page_canvas_configure(self, event):
        self.page_canvas.itemconfigure(self.page_window, width=event.width)

    def _bind_mousewheel(self, widget):
        widget.bind_all("<MouseWheel>", self._on_mousewheel)

    def _on_mousewheel(self, event):
        self.page_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _enter_exam_mode(self):
        self.update_idletasks()
        self.exam_window_handle = self.winfo_id()
        self.attributes("-fullscreen", True)
        self.focus_force()

    def _exit_exam_mode(self):
        self.attributes("-fullscreen", False)
        if self.window_monitor_job is not None:
            self.after_cancel(self.window_monitor_job)
            self.window_monitor_job = None

    def _schedule_window_monitor(self):
        if not self.exam_started:
            return
        self._check_active_window()
        self.window_monitor_job = self.after(1000, self._schedule_window_monitor)

    def _check_active_window(self):
        if self.user32 is None or self.kernel32 is None:
            return

        active_handle = self.user32.GetForegroundWindow()
        if not active_handle:
            return

        active_process_id = ctypes.c_ulong()
        self.user32.GetWindowThreadProcessId(active_handle, ctypes.byref(active_process_id))

        if active_process_id.value == self.process_id:
            self.window_warning_active = False
            return

        if not self.window_warning_active:
            self._register_window_warning()

    def _on_focus_out_event(self, _event):
        if not self.exam_started:
            return
        self.after(150, self._check_focus_after_event)

    def _check_focus_after_event(self):
        if not self.exam_started:
            return
        if self.focus_displayof() is None:
            self._register_window_warning()

    def _register_window_warning(self):
        if self.window_warning_active:
            return
        self.window_warning_active = True
        self.window_change_count += 1
        self.window_count_var.set(str(self.window_change_count))
        self._update_suspicion_score()
        warning_text = f"Window warning: active window changed ({self.window_change_count})"
        self._update_proctor_ui(warning_text)

    def _on_close(self):
        self._exit_exam_mode()
        if self.proctor is not None:
            self.proctor.stop()
        self.destroy()

    @staticmethod
    def _format_seconds(total_seconds):
        minutes = total_seconds // 60
        seconds = total_seconds % 60
        return f"{minutes:02d}:{seconds:02d}"

    @staticmethod
    def _is_valid_email(value):
        return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value))

    def _calculate_suspicion_score(self):
        return min(100, (self.no_face_count * 4) + (self.window_change_count * 20))

    def _update_suspicion_score(self):
        score = self._calculate_suspicion_score()
        self.suspicion_progress_var.set(score)
        self.suspicion_score_var.set(f"{score}%")


if __name__ == "__main__":
    app = ExamApp()
    app.mainloop()
