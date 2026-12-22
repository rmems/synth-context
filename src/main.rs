use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{collections::HashSet, env, error::Error, ffi::OsStr, fs};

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
        if !unique_ids(self.events.iter().map(|event| event.id.as_str())) {
            return Err("event IDs must be nonempty and unique".into());
        }
        if !unique_ids(self.routes.iter().map(|route| route.id.as_str())) {
            return Err("route IDs must be nonempty and unique".into());
        }
        self.validate_history()
    }

    fn validate_history(&self) -> Result<()> {
        let mut revisions = HashSet::new();
        let mut latest = 0;
        for event in &self.events {
            match &event.kind {
                Kind::Instruction { revision, .. } => {
                    if *revision <= latest {
                        return Err("instruction revisions must increase".into());
                    }
                    latest = *revision;
                    revisions.insert(*revision);
                }
                Kind::Approval { revision, .. } if !revisions.contains(revision) => {
                    return Err("approval must name an observed revision".into());
                }
                _ => {}
            }
            event.kind.validate_text()?;
        }
        Ok(())
    }
}

fn unique_ids<'a>(mut ids: impl Iterator<Item = &'a str>) -> bool {
    let mut seen = HashSet::new();
    ids.all(|id| !id.trim().is_empty() && seen.insert(id))
}

impl Kind {
    fn validate_text(&self) -> Result<()> {
        let text = match self {
            Self::Instruction { target, .. } | Self::Approval { target, .. } => target,
            Self::Note { text } => text,
        };
        if text.trim().is_empty() {
            return Err("event targets and notes must be nonempty".into());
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

impl Selection {
    fn validate_budget(self, budget: usize) -> Result<()> {
        if matches!(self, Self::Evidence) && budget < 2 {
            return Err(
                "evidence selection requires two slots for the instruction and approval".into(),
            );
        }
        Ok(())
    }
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
        self.selection.validate_budget(self.budget)?;
        if self.version != 1 {
            return Err("unsupported checkpoint version".into());
        }
        if self.input_digest != input_digest {
            return Err("checkpoint input mismatch".into());
        }
        if !self.valid_position(task) {
            return Err("invalid checkpoint position or retained records".into());
        }
        Ok(())
    }

    fn valid_position(&self, task: &Task) -> bool {
        self.next <= task.events.len()
            && self.retained.len() <= self.budget
            && self.retained.iter().all(|index| *index < self.next)
            && self.retained.windows(2).all(|pair| pair[0] < pair[1])
            && (!matches!(self.selection, Selection::Full) || self.retained.len() == self.next)
    }

    fn advance(&mut self, task: &Task, end: usize) -> Result<()> {
        self.selection.validate_budget(self.budget)?;
        if end < self.next || end > task.events.len() {
            return Err("checkpoint position outside input".into());
        }
        if matches!(self.selection, Selection::Full) && end > self.budget {
            return Err("full context exceeds its budget".into());
        }
        for index in self.next..end {
            self.retained.push(index);
            if self.retained.len() > self.budget {
                self.evict(task);
            }
        }
        self.next = end;
        Ok(())
    }

    fn evict(&mut self, task: &Task) {
        let remove = match self.selection {
            Selection::Full | Selection::Tail => 0,
            Selection::Evidence => {
                let (instruction, approval) = decisive(task, &self.retained);
                self.retained
                    .iter()
                    .position(|&candidate| {
                        Some(candidate) != instruction && Some(candidate) != approval
                    })
                    .expect("at least three candidates for at most two decisive records")
            }
        };
        self.retained.remove(remove);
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

const USAGE: &str = "usage: synth-context replay INPUT STRATEGY BUDGET ROUTING | checkpoint INPUT STRATEGY BUDGET ROUTING NEXT | resume INPUT CHECKPOINT";

fn option(value: &OsStr) -> Result<&str> {
    value
        .to_str()
        .ok_or_else(|| "expected a UTF-8 option".into())
}

fn replay_options(
    digest: String,
    selection: &OsStr,
    budget: &OsStr,
    routing: &OsStr,
) -> Result<Checkpoint> {
    Ok(Checkpoint::new(
        digest,
        option(budget)?.parse()?,
        serde_json::from_value(option(selection)?.into())?,
        serde_json::from_value(option(routing)?.into())?,
    ))
}

fn print_outcome(mut replay: Checkpoint, task: &Task) -> Result<()> {
    replay.advance(task, task.events.len())?;
    println!("{}", serde_json::to_string(&replay.outcome(task))?);
    Ok(())
}

fn save_checkpoint(mut replay: Checkpoint, task: &Task, next: &OsStr) -> Result<()> {
    replay.advance(task, option(next)?.parse()?)?;
    println!("{}", serde_json::to_string(&replay)?);
    Ok(())
}

fn resume_checkpoint(checkpoint: &OsStr, task: &Task, digest: &str) -> Result<()> {
    let replay: Checkpoint = serde_json::from_slice(&fs::read(checkpoint)?)?;
    replay.validate(task, digest)?;
    print_outcome(replay, task)
}

fn dispatch(
    command: &OsStr,
    rest: &[std::ffi::OsString],
    task: &Task,
    digest: String,
) -> Result<()> {
    match (command.to_str(), rest) {
        (Some("replay"), [selection, budget, routing]) => {
            print_outcome(replay_options(digest, selection, budget, routing)?, task)
        }
        (Some("checkpoint"), [selection, budget, routing, next]) => save_checkpoint(
            replay_options(digest, selection, budget, routing)?,
            task,
            next,
        ),
        (Some("resume"), [checkpoint]) => resume_checkpoint(checkpoint, task, &digest),
        _ => Err(USAGE.into()),
    }
}

fn run(args: &[std::ffi::OsString]) -> Result<()> {
    let [command, input, rest @ ..] = args else {
        return Err(USAGE.into());
    };
    let bytes = fs::read(input)?;
    let task: Task = serde_json::from_slice(&bytes)?;
    task.validate()?;
    let digest = format!("{:x}", Sha256::digest(&bytes));
    dispatch(command, rest, &task, digest)
}

fn main() {
    // Discard argv[0]; the remaining arguments are only local replay options.
    // nosemgrep: args-os
    let args: Vec<_> = env::args_os().skip(1).collect();
    if let Err(error) = run(&args) {
        eprintln!("{error}");
        std::process::exit(1);
    }
}
