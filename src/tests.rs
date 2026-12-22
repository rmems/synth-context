use super::*;

fn print_fixture() -> (&'static [u8], Task) {
    let bytes = include_bytes!("../fixtures/print.json");
    let task: Task = serde_json::from_slice(bytes).unwrap();
    task.validate().unwrap();
    (bytes, task)
}

#[test]
fn all_checkpoint_positions_match_uninterrupted_execution() {
    let (bytes, task) = print_fixture();
    let digest = format!("{:x}", Sha256::digest(bytes));
    for (selection, budget) in [
        (Selection::Full, task.events.len()),
        (Selection::Tail, 2),
        (Selection::Evidence, 2),
        (Selection::Tail, 1),
        (Selection::Tail, 0),
    ] {
        let mut full = Checkpoint::new(digest.clone(), budget, selection, Routing::Cheapest);
        full.advance(&task, task.events.len()).unwrap();
        let expected = serde_json::to_value(full.outcome(&task)).unwrap();

        for next in 0..=task.events.len() {
            let mut initial = Checkpoint::new(digest.clone(), budget, selection, Routing::Cheapest);
            initial.advance(&task, next).unwrap();
            let mut resumed: Checkpoint =
                serde_json::from_slice(&serde_json::to_vec(&initial).unwrap()).unwrap();
            resumed.validate(&task, &digest).unwrap();
            resumed.advance(&task, task.events.len()).unwrap();
            assert_eq!(
                serde_json::to_value(resumed.outcome(&task)).unwrap(),
                expected
            );
        }
    }
}

#[test]
fn evidence_preserves_the_correction_and_its_own_approval() {
    let (_, task) = print_fixture();
    let mut replay = Checkpoint::new(String::new(), 2, Selection::Evidence, Routing::Cheapest);
    replay.advance(&task, task.events.len()).unwrap();
    let result = replay.outcome(&task);
    assert_eq!(result.retained, ["print-correction", "print-accept"]);
    assert!(
        matches!(result.action, Action::Proceed { target, route, .. }
        if target == "recycled labels" && route == "local")
    );
}

#[test]
fn stale_and_wrong_target_approvals_do_not_authorize_a_correction() {
    let task: Task =
        serde_json::from_slice(include_bytes!("../fixtures/print-missing.json")).unwrap();
    task.validate().unwrap();
    let mut replay = Checkpoint::new(String::new(), 2, Selection::Evidence, Routing::Cheapest);
    replay.advance(&task, task.events.len()).unwrap();
    let result = replay.outcome(&task);
    assert!(result.retained.contains(&"print-correction".into()));
    assert!(matches!(
        result.action,
        Action::Abstain {
            reason: "missing_approval"
        }
    ));
}

#[test]
fn invalid_checkpoint_or_insufficient_full_budget_is_rejected() {
    let (_, task) = print_fixture();
    let mut replay = Checkpoint::new("fixture".into(), 2, Selection::Full, Routing::Cheapest);
    assert!(replay.advance(&task, task.events.len()).is_err());
    replay.advance(&task, 2).unwrap();
    assert!(replay.validate(&task, "different").is_err());
    replay.version = 2;
    assert!(replay.validate(&task, "fixture").is_err());
    replay.version = 1;
    replay.retained[1] = 2;
    assert!(replay.validate(&task, "fixture").is_err());
}

#[test]
fn resume_rejects_oversized_full_context() {
    let (_, task) = print_fixture();
    let mut replay = Checkpoint::new("fixture".into(), 2, Selection::Full, Routing::Cheapest);
    replay.advance(&task, 2).unwrap();
    replay.budget = 1;
    assert!(replay.validate(&task, "fixture").is_err());
}

#[test]
fn evidence_budget_must_hold_both_decisive_records() {
    let (_, task) = print_fixture();
    for budget in [0, 1] {
        let mut replay = Checkpoint::new(
            "fixture".into(),
            budget,
            Selection::Evidence,
            Routing::Cheapest,
        );
        assert!(replay.advance(&task, 2).is_err());
        assert!(replay.validate(&task, "fixture").is_err());
    }
}
