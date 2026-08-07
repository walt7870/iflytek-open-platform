# coding=utf-8
"""Compare recognition text against annotation text.

The previous implementation converted text to HTK MLF and then called HResults.
That path was fragile for plain text input: long lines could be collapsed into a
single token, malformed MLF was generated when there was no path separator in
the audio line, and the static hmmlist did not match uploaded text tokens. This
module keeps the output shape similar while doing the alignment directly.
"""

import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime


PUNCTUATION_RE = re.compile(r"[！!,;:?\"、，；.。？：”“’'‘\-—（）()\[\]{}《》<>/\\|]+")
TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[a-zA-Z0-9]+")
AUDIO_LINE_RE = re.compile(r".*\.(wav|pcm|mp3|m4a|aac|flac|ogg|opus)$", re.IGNORECASE)


@dataclass
class Utterance:
    key: str
    display_name: str
    text_parts: list


@dataclass
class AlignmentStats:
    hits: int = 0
    deletions: int = 0
    substitutions: int = 0
    insertions: int = 0
    ref_total: int = 0

    def add(self, other):
        self.hits += other.hits
        self.deletions += other.deletions
        self.substitutions += other.substitutions
        self.insertions += other.insertions
        self.ref_total += other.ref_total

    @property
    def correct(self):
        if self.ref_total == 0:
            return 100.0 if self.insertions == 0 else 0.0
        return self.hits * 100.0 / self.ref_total

    @property
    def accuracy(self):
        if self.ref_total == 0:
            return 100.0 if self.insertions == 0 else 0.0
        return (self.hits - self.insertions) * 100.0 / self.ref_total

    @property
    def is_sentence_correct(self):
        return self.deletions == 0 and self.substitutions == 0 and self.insertions == 0


def read_text_file(file_name):
    encodings = ("utf-8-sig", "utf-8", "gbk", "gb2312", "big5", "latin1")
    for encoding in encodings:
        try:
            with open(file_name, "r", encoding=encoding) as file:
                return file.read()
        except UnicodeDecodeError:
            continue

    with open(file_name, "r", encoding="utf-8", errors="replace") as file:
        return file.read()


def clean_line(line):
    line = line.replace("\ufffd", "")
    line = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", "", line)
    return line.strip()


def utterance_key(audio_name):
    base_name = os.path.basename(audio_name.strip().strip("\"'"))
    stem, _ = os.path.splitext(base_name)
    return stem or base_name or "gpt"


def parse_transcript(file_name, default_display_name, default_key="__default__"):
    content = read_text_file(file_name)
    utterances = []
    current = None

    def ensure_current():
        nonlocal current
        if current is None:
            current = Utterance(key=default_key, display_name=default_display_name, text_parts=[])
            utterances.append(current)
        return current

    for raw_line in content.splitlines():
        line = clean_line(raw_line)
        if not line:
            continue

        if AUDIO_LINE_RE.match(line):
            key = utterance_key(line)
            display_name = os.path.basename(line.strip().strip("\"'")) or default_display_name
            current = Utterance(key=key, display_name=display_name, text_parts=[])
            utterances.append(current)
            continue

        ensure_current().text_parts.append(line)

    if not utterances:
        utterances.append(Utterance(key=default_key, display_name=default_display_name, text_parts=[]))

    return utterances


def tokenize(text):
    normalized = PUNCTUATION_RE.sub(" ", text.lower())
    return TOKEN_RE.findall(normalized)


def align_tokens(reference_tokens, recognition_tokens):
    rows = len(reference_tokens)
    cols = len(recognition_tokens)
    dp = [[0] * (cols + 1) for _ in range(rows + 1)]

    for i in range(1, rows + 1):
        dp[i][0] = i
    for j in range(1, cols + 1):
        dp[0][j] = j

    for i in range(1, rows + 1):
        for j in range(1, cols + 1):
            sub_cost = 0 if reference_tokens[i - 1] == recognition_tokens[j - 1] else 1
            dp[i][j] = min(
                dp[i - 1][j] + 1,
                dp[i][j - 1] + 1,
                dp[i - 1][j - 1] + sub_cost,
            )

    stats = AlignmentStats(ref_total=rows)
    i, j = rows, cols
    while i > 0 or j > 0:
        if i > 0 and j > 0 and reference_tokens[i - 1] == recognition_tokens[j - 1] and dp[i][j] == dp[i - 1][j - 1]:
            stats.hits += 1
            i -= 1
            j -= 1
        elif i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + 1:
            stats.substitutions += 1
            i -= 1
            j -= 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            stats.deletions += 1
            i -= 1
        else:
            stats.insertions += 1
            j -= 1

    return stats


def build_map(utterances):
    grouped = {}
    for index, utterance in enumerate(utterances, start=1):
        key = utterance.key or f"utt_{index}"
        if key in grouped:
            key = f"{key}_{index}"
        grouped[key] = utterance
    return grouped


def compare_files(recognition_file, annotation_file, recognition_display_name=None, annotation_display_name=None):
    recognition_display_name = recognition_display_name or os.path.basename(recognition_file) or "识别结果"
    annotation_display_name = annotation_display_name or os.path.basename(annotation_file) or "标注文件"
    recognition_map = build_map(parse_transcript(recognition_file, recognition_display_name))
    annotation_map = build_map(parse_transcript(annotation_file, annotation_display_name))
    ordered_keys = list(annotation_map.keys())
    ordered_keys.extend(key for key in recognition_map.keys() if key not in annotation_map)

    file_results = []
    total = AlignmentStats()
    sentence_total = 0
    sentence_correct = 0

    for key in ordered_keys:
        annotation = annotation_map.get(key)
        recognition = recognition_map.get(key)
        display_name = (
            recognition.display_name if recognition else
            annotation.display_name if annotation else
            f"{key}.wav"
        )
        reference_tokens = tokenize(" ".join(annotation.text_parts)) if annotation else []
        recognition_tokens = tokenize(" ".join(recognition.text_parts)) if recognition else []
        stats = align_tokens(reference_tokens, recognition_tokens)
        total.add(stats)

        sentence_total += 1
        if stats.is_sentence_correct:
            sentence_correct += 1

        file_results.append((display_name, stats, reference_tokens, recognition_tokens))

    return file_results, total, sentence_total, sentence_correct


def fmt(value):
    return f"{value:.2f}"


def print_compare_result(recognition_file, annotation_file, recognition_display_name=None, annotation_display_name=None):
    recognition_display_name = recognition_display_name or os.path.basename(recognition_file)
    annotation_display_name = annotation_display_name or os.path.basename(annotation_file)
    file_results, total, sentence_total, sentence_correct = compare_files(
        recognition_file,
        annotation_file,
        recognition_display_name,
        annotation_display_name,
    )
    sentence_percent = sentence_correct * 100.0 / sentence_total if sentence_total else 100.0

    print("\n=== HResults 比较结果 ===")
    print("------------------------ Sentence Scores --------------------------")
    print("=============== Text Results Analysis 识别对比 =================")
    print(f"  Date: {datetime.now().strftime('%a %b %d %H:%M:%S %Y')}")
    print(f"  Ref : {annotation_display_name}")
    print(f"  Rec : {recognition_display_name}")
    print("-------------------------- File Results ---------------------------")

    for display_name, stats, reference_tokens, recognition_tokens in file_results:
        print(
            f"{display_name}:  {fmt(stats.correct)}({fmt(stats.accuracy)})  "
            f"[H={stats.hits:4d}, D={stats.deletions:3d}, S={stats.substitutions:3d}, "
            f"I={stats.insertions:3d}, N={stats.ref_total:4d}]"
        )
        if stats.ref_total == 0 and stats.insertions:
            print("  WARN: 标注为空但识别结果非空，全部按插入计算")

    print("------------------------ Overall Results --------------------------")
    print(
        f"SENT: %Correct={fmt(sentence_percent)} "
        f"[H={sentence_correct}, S={sentence_total - sentence_correct}, N={sentence_total}]"
    )
    print(
        f"WORD: %Corr={fmt(total.correct)}, Acc={fmt(total.accuracy)} "
        f"[H={total.hits}, D={total.deletions}, S={total.substitutions}, "
        f"I={total.insertions}, N={total.ref_total}]"
    )
    print("===================================================================")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("使用方法：python compare.py 结果文件 标注文件")
        sys.exit(1)

    rec_display = sys.argv[3] if len(sys.argv) > 3 else None
    ref_display = sys.argv[4] if len(sys.argv) > 4 else None
    print_compare_result(sys.argv[1], sys.argv[2], rec_display, ref_display)
