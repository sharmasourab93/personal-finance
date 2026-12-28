from tools.benchmark_investment_pdf import run


def test_synthetic_benchmark_reads_every_page():
    result = run(2)
    assert result["rows"] == 72 and result["peak_mib"] > 0
