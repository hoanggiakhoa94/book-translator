"""Translate technical PDF books (English -> Vietnamese) with a local Ollama model.

Pipeline:
    split    -> optional: cut the PDF into smaller PDFs (by chapter or N pages)
    extract  -> PDF -> structured blocks per chapter (headings, paragraphs, lists, code, images)
    translate-> only prose blocks are sent to the model, grouped into token-bounded chunks;
                code blocks and images are never sent. Progress is saved per chunk (resumable).
    build    -> Markdown + HTML + EPUB from the translated blocks.
"""
