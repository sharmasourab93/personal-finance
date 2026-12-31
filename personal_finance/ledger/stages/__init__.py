"""The stages of a run. A new stage is one more line in this list."""

from ledger.runner import Stage
from ledger.stages.assets import FillAssets
from ledger.stages.cash import FillCashAndDeposits
from ledger.stages.categorize import ApplyRules, GiveLikelyType
from ledger.stages.check import CheckLedger
from ledger.stages.dues import UseDueLinks
from ledger.stages.income import MatchIncomeAndLoan
from ledger.stages.refunds import MatchRefunds
from ledger.stages.rows import AddRows
from ledger.stages.transfers import MatchTransfers
from ledger.storage.assets import AssetStore
from ledger.storage.cash import CashStore
from ledger.storage.categories import CategoryStore
from ledger.storage.checks import CheckStore
from ledger.storage.database import Database
from ledger.storage.evidence import EvidenceStore
from ledger.storage.income import IncomeStore
from ledger.storage.links import LinkStore
from ledger.storage.transactions import TransactionStore


def build_stages(database: Database) -> list[Stage]:
    """Matching comes before rules, because the text can mislead."""
    transactions = TransactionStore(database)
    links = LinkStore(database)
    categories = CategoryStore(database)
    return [
        AddRows(EvidenceStore(database), transactions),
        UseDueLinks(transactions, links, categories),
        MatchTransfers(transactions, links, categories),
        MatchIncomeAndLoan(
            IncomeStore(database), transactions, links, categories
        ),
        FillAssets(AssetStore(database), transactions, links, categories),
        MatchRefunds(transactions, links, categories),
        ApplyRules(transactions, categories),
        FillCashAndDeposits(transactions, CashStore(database), categories),
        GiveLikelyType(transactions, categories),
        CheckLedger(CheckStore(database)),
    ]
