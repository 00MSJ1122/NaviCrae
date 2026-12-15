import asyncio
from decimal import Decimal
from types import SimpleNamespace

import pytest

from commerce_hub.contracts.validation import validate_contract
from commerce_hub.foundation.clock import digest, new_id
from commerce_hub.modules.domain.scenarios.replenishment.handler import ReplenishmentHandler


@pytest.mark.parametrize(
    'demand,available,lead,expected_target,expected_gap,expected_quantity,expected_amount',
    [
        ('1.333333333333333333333333333', '9', 14, '28', '19', '24', '4032.00'),
        ('0.1333333333333333333333333333', '0', 20, '4', '4', '24', '4032.00'),
        ('0.2', '1', 20, '6', '5', '24', '4032.00'),
        ('0.000000000001', '0', 20, '1', '1', '24', '4032.00'),
    ],
)
def test_repeating_demand_metrics_fit_contract_without_changing_purchase_rules(
    demand, available, lead, expected_target, expected_gap, expected_quantity, expected_amount
):
    fact = {
        'sku': 'PRECISION-SKU', 'warehouse': 'test warehouse', 'stock': available,
        'available': available, 'existingSupply': '0', 'dailyDemand': demand,
        'leadDays': lead, 'safetyDays': 7, 'moq': '24', 'pack': '12',
        'unitCost': '168', 'supplierName': 'test supplier',
        'quality': {'maturedOrders': 20, 'qualityComplaints': 0,
                    'threshold': '0.05', 'minCohort': 20},
    }
    request = {
        'scenario': 'REPLENISHMENT',
        'window': {'from': '2026-11-01T00:00:00Z', 'to': '2026-11-15T00:00:00Z'},
        'parameters': {'question': 'Why replenish this quantity?'},
    }
    factref = {'sourceSystem': 'SYNTHETIC_RP', 'sourceId': fact['sku'],
               'sourceVersion': digest(fact), 'contentHash': digest(fact), 'storeId': 'SA'}
    ctx = SimpleNamespace(
        manifest={'facts': [factref], 'scope': {}, 'dataAsOf': '2026-11-15T00:00:00Z',
                  'sourceMode': 'fixture'},
        binding={'analysisId': new_id(),
                 'snapshotRef': {'snapshotId': new_id(), 'manifestHash': digest(fact)}},
    )
    services = SimpleNamespace(
        snapshot_reader=SimpleNamespace(read_fact=lambda *args: fact),
        evidence_sink=SimpleNamespace(register=lambda *args: new_id()),
    )
    result = asyncio.run(ReplenishmentHandler().prepare(ctx, request, services))
    validate_contract('DomainResult', result)
    metrics = {m['metricCode']: m for m in result['metrics']}
    assert metrics['RP_TARGET']['value'] == expected_target
    assert metrics['RP_NET_GAP']['value'] == expected_gap
    assert metrics['RP_ORDER_QUANTITY']['value'] == expected_quantity
    assert metrics['RP_ORDER_AMOUNT']['value'] == expected_amount
    assert result['replenishmentAssessment']['action']['draftQuantity'] == expected_quantity
    assert Decimal(result['replenishmentAssessment']['action']['draftAmount']) == Decimal(expected_amount)
    assert metrics['RP_TARGET']['status'] == 'COMPLETE'
    assert all(Decimal(row['balance']) == Decimal(row['balance']).to_integral_value()
               and Decimal(row['demand']) == Decimal(row['demand']).to_integral_value()
               for row in result['replenishmentAssessment']['daily'])
