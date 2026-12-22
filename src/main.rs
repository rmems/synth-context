use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{collections::HashSet, env, error::Error, fs};

#[cfg(test)]
mod tests;

type Result<T> = std::result::Result<T, Box<dyn Error>>;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Task {
    events: Vec<Event>,
    routes: Vec<Route>,
    limits: Resources,
}

#[derive(Deserialize)]
struct Event {
    id: String,
    #[serde(flatten)]
    kind: Kind,
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Kind {
    Instruction {
        revision: u32,
        target: String,
        review: u32,
    },
    Approval {
        revision: u32,
        target: String,
    },
    Note {
        text: String,
    },
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Resources {
    credits: u32,
    latency_ms: u32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Route {
    id: String,
    review: u32,
    resources: Resources,
}

impl Task {
    fn validate(&self) -> Result<()> {
        let mut event_ids = HashSet::new();
        let mut route_ids = HashSet::new();
        let mut revisions = HashSet::new();
        let mut latest = 0;
        for event in &self.events {
            if event.id.trim().is_empty() || !event_ids.insert(&event.id) {
                return Err("event IDs must be nonempty and unique".into());
            }
            match &event.kind {
                Kind::Instruction {
                    revision, target, ..
                } => {
                    if *revision <= latest || target.trim().is_empty() {
                        return Err("instruction revisions must increase and name a target".into());
                    }
                    latest = *revision;
                    revisions.insert(*revision);
                }
                Kind::Approval { revision, target } => {
                    if !revisions.contains(revision) || target.trim().is_empty() {
                        return Err("approval must name a target and an observed revision".into());
                    }
                }
                Kind::Note { text } if text.trim().is_empty() => {
                    return Err("notes must be nonempty".into());
                }
                Kind::Note { .. } => {}
            }
        }
        for route in &self.routes {
            if route.id.trim().is_empty() || !route_ids.insert(&route.id) {
                return Err("route IDs must be nonempty and unique".into());
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Selection {
    Full,
    Tail,
    Evidence,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Routing {
    Cheapest,
    Fastest,
}

// A checkpoint references only the retained events in the immutable replay input.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Checkpoint {
    version: u32,
    input_digest: String,
    next: usize,
    retained: Vec<usize>,
    budget: usize,
    selection: Selection,
    routing: Routing,
}

impl Checkpoint {
    fn new(input_digest: String, budget: usize, selection: Selection, routing: Routing) -> Self {
        Self {
            version: 1,
            input_digest,
            next: 0,
            retained: Vec::new(),
            budget,
            selection,
            routing,
        }
    }

    fn validate(&self, task: &Task, input_digest: &str) -> Result<()> {
        if self.version != 1
            || self.input_digest != input_digest
            || self.next > task.events.len()
            || self.retained.len() > self.budget
            || self.retained.iter().any(|index| *index >= self.next)
            || self.retained.windows(2).any(|pair| pair[0] >= pair[1])
            || (matches!(self.selection, Selection::Full) && self.retained.len() != self.next)
        {
            return Err("invalid checkpoint or input mismatch".into());
        }
        Ok(())
    }

    fn advance(&mut self, task: &Task, end: usize) -> Result<()> {
        if end < self.next || end > task.events.len() {
            return Err("checkpoint position outside input".into());
        }
        if matches!(self.selection, Selection::Full) && end > self.budget {
            return Err("full context exceeds its budget".into());
        }
        for index in self.next..end {
            self.retained.push(index);
            if self.retained.len() > self.budget {
                let remove = match self.selection {
                    Selection::Full | Selection::Tail => 0,
                    Selection::Evidence => {
                        let (instruction, approval) = decisive(task, &self.retained);
                        self.retained
                            .iter()
                            .position(|&candidate| {
                                Some(candidate) != instruction && Some(candidate) != approval
                            })
                            .unwrap_or(self.retained.len() - 1)
                    }
                };
                self.retained.remove(remove);
            }
        }
        self.next = end;
        Ok(())
    }

    fn outcome(&self, task: &Task) -> Outcome {
        let (instruction, approval) = decisive(task, &self.retained);
        let retained = self
            .retained
            .iter()
            .map(|&i| task.events[i].id.clone())
            .collect();
        let action = match (instruction, approval) {
            (None, _) => Action::Abstain {
                reason: "missing_instruction",
            },
            (Some(_), None) => Action::Abstain {
                reason: "missing_approval",
            },
            (Some(index), Some(_)) => {
                let Kind::Instruction { target, review, .. } = &task.events[index].kind else {
                    unreachable!("decisive returns only an instruction index");
                };
                task.routes
                    .iter()
                    .filter(|route| {
                        route.review >= *review
                            && route.resources.credits <= task.limits.credits
                            && route.resources.latency_ms <= task.limits.latency_ms
                    })
                    .min_by_key(|route| {
                        let Resources {
                            credits,
                            latency_ms,
                        } = route.resources;
                        let rank = match self.routing {
                            Routing::Cheapest => (credits, latency_ms),
                            Routing::Fastest => (latency_ms, credits),
                        };
                        (rank, &route.id)
                    })
                    .map_or(
                        Action::Abstain {
                            reason: "no_feasible_route",
                        },
                        |route| Action::Proceed {
                            target: target.clone(),
                            route: route.id.clone(),
                            resources: route.resources,
                        },
                    )
            }
        };
        Outcome { retained, action }
    }
}

fn decisive(task: &Task, retained: &[usize]) -> (Option<usize>, Option<usize>) {
    let Some((instruction, revision, target)) = retained.iter().rev().find_map(|&index| {
        if let Kind::Instruction {
            revision, target, ..
        } = &task.events[index].kind
        {
            Some((index, revision, target))
        } else {
            None
        }
    }) else {
        return (None, None);
    };
    let approval = retained.iter().rev().take_while(|&&index| index > instruction).find(|&&index| {
        matches!(&task.events[index].kind, Kind::Approval { revision: approved, target: approved_target }
            if approved == revision && approved_target == target)
    });
    (Some(instruction), approval.copied())
}

#[derive(Serialize)]
struct Outcome {
    retained: Vec<String>,
    action: Action,
}

#[derive(Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum Action {
    Abstain {
        reason: &'static str,
    },
    Proceed {
        target: String,
        route: String,
        resources: Resources,
    },
}

fn run() -> Result<()> {
    let args: Vec<_> = env::args().skip(1).collect();
    let usage = "usage: synth-context replay INPUT STRATEGY BUDGET ROUTING | checkpoint INPUT STRATEGY BUDGET ROUTING NEXT | resume INPUT CHECKPOINT";
    let [command, input, rest @ ..] = args.as_slice() else {
        return Err(usage.into());
    };
    let bytes = fs::read(input)?;
    let task: Task = serde_json::from_slice(&bytes)?;
    task.validate()?;
    let digest = format!("{:x}", Sha256::digest(&bytes));
    match (command.as_str(), rest) {
        ("replay" | "checkpoint", [selection, budget, routing, tail @ ..]) => {
            let mut replay = Checkpoint::new(
                digest,
                budget.parse()?,
                serde_json::from_value(selection.as_str().into())?,
                serde_json::from_value(routing.as_str().into())?,
            );
            match (command.as_str(), tail) {
                ("replay", []) => {
                    replay.advance(&task, task.events.len())?;
                    println!("{}", serde_json::to_string(&replay.outcome(&task))?);
                }
                ("checkpoint", [next]) => {
                    replay.advance(&task, next.parse()?)?;
                    println!("{}", serde_json::to_string(&replay)?);
                }
                _ => return Err(usage.into()),
            }
        }
        ("resume", [checkpoint]) => {
            let mut replay: Checkpoint = serde_json::from_slice(&fs::read(checkpoint)?)?;
            replay.validate(&task, &digest)?;
            replay.advance(&task, task.events.len())?;
            println!("{}", serde_json::to_string(&replay.outcome(&task))?);
        }
        _ => return Err(usage.into()),
    }
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("{error}");
        std::process::exit(1);
    }
}
