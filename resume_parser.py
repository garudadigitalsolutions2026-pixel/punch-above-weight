"""
Parses PDF and DOCX resumes into plain text.
"""

import re
from pathlib import Path


def parse_pdf(file_path: str) -> str:
    import fitz  # PyMuPDF
    doc = fitz.open(file_path)
    text = ""
    for page in doc:
        text += page.get_text()
    doc.close()
    return text.strip()


def parse_docx(file_path: str) -> str:
    from docx import Document
    doc = Document(file_path)
    return "\n".join(para.text for para in doc.paragraphs if para.text.strip())


def parse_resume(file_path: str) -> str:
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Resume file not found: {file_path}")

    ext = path.suffix.lower()
    if ext == ".pdf":
        return parse_pdf(file_path)
    elif ext in (".docx", ".doc"):
        return parse_docx(file_path)
    else:
        raise ValueError(f"Unsupported file type: {ext}. Use PDF or DOCX.")


def extract_contact_info(text: str) -> dict:
    email = re.findall(r"[\w.+-]+@[\w-]+\.[a-zA-Z]{2,}", text)
    phone = re.findall(r"(\+?\d[\d\s\-().]{7,}\d)", text)
    linkedin = re.findall(r"linkedin\.com/in/[\w-]+", text, re.IGNORECASE)

    return {
        "email": email[0] if email else None,
        "phone": phone[0].strip() if phone else None,
        "linkedin": linkedin[0] if linkedin else None,
    }


def extract_location_from_text(text: str) -> str:
    """
    Fast regex-based location extraction from resume text.
    Looks for city/country patterns in the first 500 chars (header area).
    Falls back to empty string — Gemini will handle it if this misses.
    """
    header = text[:600]

    # Patterns: "Prague, Czech Republic" / "Praha, CZ" / "Berlin, Germany" etc.
    patterns = [
        r"\b(Prague|Praha|Brno|Ostrava|Plzeň)\b[,\s]+(?:Czech Republic|Czechia|CZ|CR)?",
        r"\b([A-Z][a-z]+(?:\s[A-Z][a-z]+)?),\s*([A-Z][a-z]+(?:\s[A-Z][a-z]+)?)\b",
        r"\b(Czech Republic|Czechia|Slovakia|Poland|Germany|Austria|Hungary|Netherlands|UK|France|Spain|Italy)\b",
    ]

    for pattern in patterns:
        match = re.search(pattern, header)
        if match:
            return match.group(0).strip().rstrip(",")

    return ""


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: python resume_parser.py <path_to_resume>")
        sys.exit(1)

    text = parse_resume(sys.argv[1])
    contacts = extract_contact_info(text)
    print("=== RESUME TEXT (first 500 chars) ===")
    print(text[:500])
    print("\n=== CONTACT INFO ===")
    for k, v in contacts.items():
        print(f"{k}: {v}")
