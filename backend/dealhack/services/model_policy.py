"""Cost and confidential-data policy. Benchmarked capabilities are input; not hard-coded allocation percentages."""
class NoCompliantModel(Exception):pass

def choose_model(task, candidates, minimum_score, confidential=True):
    """Select lowest-cost approved candidate that MEETS that task's measured threshold."""
    valid=[]
    for c in candidates:
        if not c.get('approved'):continue
        if task not in c.get('benchmarks',{}):continue
        score=c['benchmarks'][task]
        if score<minimum_score:continue
        if confidential and (not c.get('contract_prohibits_training_on_inputs') or not c.get('data_retention_approved')):continue
        valid.append(c)
    if not valid:raise NoCompliantModel('No model meets quality and data protection gates')
    return min(valid,key=lambda x:x['estimated_task_cost'])
