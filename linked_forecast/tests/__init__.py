from importlib.util import find_spec

from . import test_services
from . import test_cycle
from . import test_order_figures
from . import test_review_flow
from . import test_expenses
from . import test_budget
from . import test_access
from . import test_import
from . import test_screens
from . import test_staging_findings

# The specification cases carry figures from the confidential Test Scenarios
# tab. The file is kept out of a public repository and runs where it is present.
if find_spec(__name__ + '.test_spec_cases'):
    from . import test_spec_cases
