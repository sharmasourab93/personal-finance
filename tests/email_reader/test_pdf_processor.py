"""Unit tests for reading and rewriting statement PDFs in memory."""

from io import BytesIO
from unittest.mock import Mock

import pytest
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.errors import PdfReadError, PdfStreamError
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)
from pypdf.xmp import XmpInformation

from email_reader.core.errors import PdfProcessingError
from email_reader.file_processor import PdfProcessor

_PASSWORD = "sensitive-synthetic-password"
_TITLE = "Synthetic statement title"
_LOCALIZED_TITLES = {"x-default": _TITLE, "en-IN": "Synthetic localized title"}
_PAGE_CONTENT = b"q 1 0 0 1 0 0 cm Q\n"
_PARSER_SECRET = "sensitive-synthetic-parser-detail"


@pytest.fixture
def processor():
    return PdfProcessor()


@pytest.fixture
def make_pdf():
    def create(*, algorithm=None, pages=2, title=True, with_content=True):
        with PdfWriter() as writer:
            for index in range(pages):
                page = writer.add_blank_page(width=200 + index, height=300)
                if with_content:
                    stream = DecodedStreamObject()
                    stream.set_data(_PAGE_CONTENT)
                    page.replace_contents(stream)
            if title:
                writer.add_metadata({"/Title": _TITLE})
                xmp = XmpInformation.create()
                xmp.dc_title = _LOCALIZED_TITLES
                writer.xmp_metadata = xmp
            if algorithm:
                writer.encrypt(_PASSWORD, algorithm=algorithm)
            output = BytesIO()
            writer.write(output)
            return output.getvalue()

    return create


def test_unencrypted_pdf_is_validated_and_returned_byte_for_byte(
    processor, make_pdf
):
    document = make_pdf()

    assert processor.is_encrypted(document) is False
    assert processor.validate_pdf(document) is None
    assert processor.unlock_pdf(document, "unused-password") is document


@pytest.mark.parametrize("algorithm", ["AES-256", "RC4-128"])
def test_unlock_rewrites_real_pdf_and_preserves_pages_text_stream_and_titles(
    processor, make_pdf, algorithm, caplog
):
    encrypted = make_pdf(algorithm=algorithm)
    caplog.set_level("DEBUG", logger="email_reader.file_processor")

    assert processor.is_encrypted(encrypted) is True
    unlocked = processor.unlock_pdf(encrypted, _PASSWORD)

    assert unlocked != encrypted
    assert processor.is_encrypted(unlocked) is False
    assert processor.validate_pdf(unlocked) is None
    reader = PdfReader(BytesIO(unlocked), strict=True)
    assert len(reader.pages) == 2
    assert [page.mediabox.width for page in reader.pages] == [200, 201]
    assert [page.get_contents().get_data() for page in reader.pages] == [
        _PAGE_CONTENT,
        _PAGE_CONTENT,
    ]
    assert reader.metadata.title == _TITLE
    assert reader.xmp_metadata.dc_title == _LOCALIZED_TITLES
    assert "Rewrote and validated decrypted PDF" in caplog.text
    assert _PASSWORD not in caplog.text
    assert _TITLE not in caplog.text


def test_titleless_encrypted_pdf_rewrites_without_inventing_title(
    processor, make_pdf
):
    unlocked = processor.unlock_pdf(
        make_pdf(algorithm="AES-256", title=False), _PASSWORD
    )
    reader = PdfReader(BytesIO(unlocked), strict=True)

    assert reader.metadata.title is None
    assert reader.xmp_metadata is None
    assert len(reader.pages) == 2


@pytest.mark.parametrize(
    ("password", "expected"),
    [
        (None, "pdf_password_unavailable"),
        ("", "pdf_password_unavailable"),
        (b"bytes-are-not-a-password", "pdf_password_unavailable"),
        ("sensitive-wrong-password", "pdf_password_invalid"),
    ],
)
def test_wrong_or_missing_password_is_classified_without_logging_it(
    processor, make_pdf, caplog, password, expected
):
    encrypted = make_pdf(algorithm="AES-256")

    with pytest.raises(PdfProcessingError) as caught:
        processor.unlock_pdf(encrypted, password)

    assert caught.value.code == expected
    assert expected in caplog.text
    assert "sensitive-wrong-password" not in str(caught.value) + caplog.text
    assert _PASSWORD not in str(caught.value) + caplog.text


def test_validation_rejects_encrypted_document(processor, make_pdf):
    with pytest.raises(PdfProcessingError) as caught:
        processor.validate_pdf(make_pdf(algorithm="AES-256"))

    assert caught.value.code == "encrypted_pdf_rejected"


@pytest.mark.parametrize(
    "entry_point", ["is_encrypted", "validate_pdf", "unlock_pdf"]
)
@pytest.mark.parametrize(
    "document",
    [
        b"",
        None,
        "string",
        bytearray(b"bytes"),
        b"sensitive-synthetic-parser-detail",
    ],
)
def test_invalid_pdf_input_is_rejected_without_parser_details(
    processor, caplog, entry_point, document
):
    with pytest.raises(PdfProcessingError) as caught:
        getattr(processor, entry_point)(document)

    assert caught.value.code == "invalid_pdf"
    assert _PARSER_SECRET not in str(caught.value) + caplog.text
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.parametrize("entry_point", ["validate_pdf", "unlock_pdf"])
def test_pdf_with_zero_pages_fails_validation(
    processor, make_pdf, entry_point
):
    with pytest.raises(PdfProcessingError) as caught:
        getattr(processor, entry_point)(make_pdf(pages=0))

    assert caught.value.code == "empty_pdf"


def test_pdf_dependency_import_error_is_classified(
    processor, monkeypatch, caplog
):
    monkeypatch.delattr("pypdf.PdfReader")

    with pytest.raises(PdfProcessingError) as caught:
        processor.validate_pdf(b"not read")

    assert caught.value.code == "pdf_library_unavailable"
    assert "pdf_library_unavailable" in caplog.text


@pytest.mark.parametrize("failing_attribute", ["get_data", "operations"])
def test_corrupt_lazy_page_content_has_safe_error(
    processor, monkeypatch, caplog, failing_attribute
):
    if failing_attribute == "get_data":
        contents = Mock()
        contents.get_data.side_effect = PdfReadError(_PARSER_SECRET)
    else:

        class BrokenOperations:
            def get_data(self):
                return b"content"

            @property
            def operations(self):
                raise PdfReadError(_PARSER_SECRET)

        contents = BrokenOperations()
    page = Mock(spec=PageObject)
    page.get_contents.return_value = contents
    monkeypatch.setattr(
        "pypdf.PdfReader",
        Mock(
            return_value=Mock(spec=PdfReader, is_encrypted=False, pages=[page])
        ),
    )

    with pytest.raises(PdfProcessingError) as caught:
        processor.validate_pdf(b"synthetic")

    assert caught.value.code == "unreadable_pdf"
    assert "unreadable_pdf" in caplog.text
    assert _PARSER_SECRET not in str(caught.value) + caplog.text


def test_pdf_decrypt_exception_is_sanitized(processor, monkeypatch, caplog):
    reader = Mock(spec=PdfReader, is_encrypted=True)
    reader.decrypt.side_effect = PdfReadError(_PARSER_SECRET)
    monkeypatch.setattr("pypdf.PdfReader", Mock(return_value=reader))

    with pytest.raises(PdfProcessingError) as caught:
        processor.unlock_pdf(b"synthetic", _PASSWORD)

    assert caught.value.code == "pdf_decryption_failed"
    assert "pdf_decryption_failed" in caplog.text
    assert _PASSWORD not in str(caught.value) + caplog.text
    assert _PARSER_SECRET not in str(caught.value) + caplog.text


def test_output_writer_failure_is_sanitized(
    processor, make_pdf, monkeypatch, caplog
):
    encrypted = make_pdf(algorithm="AES-256")
    writer = Mock(spec=PdfWriter)
    writer.write.side_effect = OSError(_PARSER_SECRET)
    monkeypatch.setattr("pypdf.PdfWriter", Mock(return_value=writer))

    with pytest.raises(PdfProcessingError) as caught:
        processor.unlock_pdf(encrypted, _PASSWORD)

    assert caught.value.code == "pdf_rewrite_failed"
    assert "pdf_rewrite_failed" in caplog.text
    assert "stage=write_output error_type=OSError" in caplog.text
    assert _PARSER_SECRET not in str(caught.value) + caplog.text


def test_unreadable_optional_xmp_does_not_prevent_page_recovery(
    processor, make_pdf, monkeypatch, caplog
):
    encrypted = make_pdf(algorithm="AES-256")
    caplog.set_level("DEBUG", logger="email_reader.file_processor")

    def broken_xmp(_):
        raise PdfReadError(_PARSER_SECRET)

    with monkeypatch.context() as local:
        local.setattr(PdfReader, "xmp_metadata", property(broken_xmp))
        unlocked = processor.unlock_pdf(encrypted, _PASSWORD)

    reader = PdfReader(BytesIO(unlocked), strict=True)
    assert len(reader.pages) == 2
    assert reader.metadata.title == _TITLE
    assert reader.xmp_metadata is None
    assert "Skipped unreadable optional PDF metadata" in caplog.text
    assert _PARSER_SECRET not in caplog.text


def test_unreadable_document_info_does_not_hide_the_xmp_title(
    processor, make_pdf, monkeypatch, caplog
):
    encrypted = make_pdf(algorithm="AES-256")
    caplog.set_level("DEBUG", logger="email_reader.file_processor")

    def broken_info(_):
        raise ValueError(_PARSER_SECRET)

    with monkeypatch.context() as local:
        local.setattr(PdfReader, "metadata", property(broken_info))
        unlocked = processor.unlock_pdf(encrypted, _PASSWORD)

    reader = PdfReader(BytesIO(unlocked), strict=True)
    assert len(reader.pages) == 2
    assert reader.metadata.title is None
    assert reader.xmp_metadata.dc_title == _LOCALIZED_TITLES
    assert "Skipped unreadable optional PDF document info" in caplog.text
    assert _PARSER_SECRET not in caplog.text


def test_rewritten_bytes_are_reopened_and_validated(
    processor, make_pdf, monkeypatch, caplog
):
    encrypted = make_pdf(algorithm="AES-256")
    writer = Mock(spec=PdfWriter)
    writer.write.return_value = None
    monkeypatch.setattr("pypdf.PdfWriter", Mock(return_value=writer))

    with pytest.raises(PdfProcessingError) as caught:
        processor.unlock_pdf(encrypted, _PASSWORD)

    assert caught.value.code == "invalid_pdf"
    writer.write.assert_called_once()
    assert "PDF input rejected" in caplog.text


def test_blank_page_without_content_stream_is_valid(processor, make_pdf):
    document = make_pdf(pages=1, with_content=False)
    assert (
        PdfReader(BytesIO(document), strict=True).pages[0].get_contents()
        is None
    )

    assert processor.validate_pdf(document) is None
    assert processor.unlock_pdf(document) is document


def test_unreadable_encryption_flag_is_sanitized(
    processor, monkeypatch, caplog
):
    class BrokenEncryptionFlag:
        @property
        def is_encrypted(self):
            raise PdfReadError(_PARSER_SECRET)

    monkeypatch.setattr(
        "pypdf.PdfReader", Mock(return_value=BrokenEncryptionFlag())
    )

    with pytest.raises(PdfProcessingError) as caught:
        processor.is_encrypted(b"synthetic")

    assert caught.value.code == "invalid_pdf"
    assert "PDF encryption check failed" in caplog.text
    assert _PARSER_SECRET not in str(caught.value) + caplog.text


def signed_pdf():
    """Print a page with a signature, a text field and a link."""
    with PdfWriter() as writer:
        page = writer.add_blank_page(width=200, height=300)
        value = DictionaryObject({NameObject("/Type"): NameObject("/Sig")})
        annotations = [
            ("/Widget", "/Sig", value),
            ("/Widget", "/Tx", TextStringObject("kept value")),
            ("/Link", None, None),
        ]
        page[NameObject("/Annots")] = ArrayObject(
            writer._add_object(
                DictionaryObject(
                    {
                        NameObject("/Type"): NameObject("/Annot"),
                        NameObject("/Subtype"): NameObject(subtype),
                        NameObject("/Rect"): ArrayObject(
                            map(NumberObject, (0, 0, 10, 10))
                        ),
                    }
                    | ({NameObject("/FT"): NameObject(field)} if field else {})
                    | (
                        {NameObject("/V"): writer._add_object(item)}
                        if item is not None
                        else {}
                    )
                )
            )
            for subtype, field, item in annotations
        )
        output = BytesIO()
        writer.write(output)
        return output.getvalue()


def annotations_after_rewrite(processor, monkeypatch, unreadable):
    """Rewrite the sample while reads of one field type's value fail."""
    original = DictionaryObject.__getitem__

    def read(self, key):
        if (
            key == "/V"
            and dict.get(self, "/FT") == unreadable
            and dict.__contains__(self, "/V")
        ):
            raise PdfStreamError("unreadable value")
        return original(self, key)

    reader = PdfReader(BytesIO(signed_pdf()), strict=True)
    with monkeypatch.context() as patch:
        patch.setattr(DictionaryObject, "__getitem__", read)
        for page in reader.pages:
            processor._repair_annotations(page)
    output = processor._rewrite_unencrypted(reader)
    page = PdfReader(BytesIO(output), strict=True).pages[0]
    return [item.get_object() for item in page["/Annots"]]


def test_a_readable_signature_value_is_kept(processor, monkeypatch):
    signature, field, link = annotations_after_rewrite(
        processor, monkeypatch, None
    )
    assert signature["/V"]["/Type"] == "/Sig"
    assert field["/V"] == "kept value"
    assert link["/Subtype"] == "/Link"


def test_only_an_unreadable_signature_value_is_removed(processor, monkeypatch):
    signature, field, link = annotations_after_rewrite(
        processor, monkeypatch, "/Sig"
    )
    assert "/V" not in signature
    assert (signature["/Subtype"], signature["/FT"]) == ("/Widget", "/Sig")
    assert field["/V"] == "kept value"
    assert link["/Subtype"] == "/Link"


def test_another_unreadable_field_value_is_left_to_the_strict_copy(
    processor, monkeypatch
):
    _, field, _ = annotations_after_rewrite(processor, monkeypatch, "/Tx")
    assert field["/V"] == "kept value"


def test_a_page_without_annotations_is_unchanged(processor, make_pdf):
    page = PdfReader(BytesIO(make_pdf(pages=1))).pages[0]
    before = dict(page)
    processor._repair_annotations(page)
    assert dict(page) == before


def pdf_with_repeated_setting(field):
    """Encrypt a page whose form field defines its text style twice."""
    with PdfWriter() as writer:
        page = writer.add_blank_page(width=200, height=300)
        stream = DecodedStreamObject()
        stream.set_data(_PAGE_CONTENT)
        page.replace_contents(stream)
        page[NameObject("/Annots")] = ArrayObject(
            [
                writer._add_object(
                    DictionaryObject(
                        {
                            NameObject("/Type"): NameObject("/Annot"),
                            NameObject("/Subtype"): NameObject("/Widget"),
                            NameObject("/FT"): NameObject(field),
                            NameObject("/DA"): TextStringObject("style"),
                            NameObject("/DX"): TextStringObject("style"),
                        }
                    )
                )
            ]
        )
        writer.encrypt(_PASSWORD, algorithm="AES-256")
        output = BytesIO()
        writer.write(output)
    document = output.getvalue()
    assert document.count(b"/DX") == 1
    # The same length, so every offset in the file stays correct.
    return document.replace(b"/DX", b"/DA")


def test_a_button_that_repeats_a_setting_is_unlocked(processor):
    unlocked = processor.unlock_pdf(
        pdf_with_repeated_setting("/Btn"), _PASSWORD
    )

    page = PdfReader(BytesIO(unlocked), strict=True).pages[0]
    button = page["/Annots"][0].get_object()
    assert (button["/FT"], button["/DA"]) == ("/Btn", "style")
    assert page.get_contents().get_data().strip() == _PAGE_CONTENT.strip()


@pytest.mark.parametrize("field", ["/Tx", "/Sig"])
def test_another_field_that_repeats_a_setting_is_refused(processor, field):
    with pytest.raises(PdfProcessingError) as caught:
        processor.unlock_pdf(pdf_with_repeated_setting(field), _PASSWORD)

    assert caught.value.code == "pdf_rewrite_failed"
