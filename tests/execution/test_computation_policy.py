import unittest

from platform_core.access import require_computation_only
from platform_core.storage import DomainError
from execution.aggregate_worker import run
from execution.result_downloads import _anonymous_allowed


class ComputationPolicyTest(unittest.TestCase):
    def test_only_safe_columns_leave_catalog_for_non_admin(self):
        policy = {'origin':'catalog', 'columns':{'count':{'classification':'aggregate'}}}
        plan = {'output_policy':policy}
        for level in (1, 2, 3, 4):
            require_computation_only(level, plan)
            for key, classification in [('value', 'health'), ('patient_id', 'public'), ('other','unknown')]:
                with self.subTest(level=level, key=key):
                    unsafe = {'output_policy':{**policy, 'columns':{key:{'classification':classification}}}}
                    with self.assertRaises(DomainError):
                        require_computation_only(level, unsafe)
                    require_computation_only(5, unsafe)

    def test_no_anonymous_clinical_export_even_for_previous_grant(self):
        from management.catalog.cohort_coverage import COVERAGE_SERVICE
        plan = {'circulation_mode':'download','output_mode':'aggregate',
                'execution_policy':{'scope':{'kind':'service_chain'}, 'min_group_size':5},
                'output_policy':{'origin':'builtin:cohort_coverage',
                                 'columns':{'count':{'classification':'aggregate'}}},
                'service_versions':{COVERAGE_SERVICE:1}}
        self.assertFalse(_anonymous_allowed(plan))

    def test_worker_rejects_unregistered_operation(self):
        with self.assertRaises(DomainError):
            run('sql', [], {}, 0, None)
