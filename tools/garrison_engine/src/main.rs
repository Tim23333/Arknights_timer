mod battle;
mod chess;
mod context;
mod preview;
mod shop;
mod wire;

use shop::{sample, Binding};
use std::io::{self, BufRead, Write};
use wire::{credentials, invalid, Device};

fn main() -> io::Result<()> {
    // The Qt-owned worker supplies validated, process-local metadata on stdin.
    // Nothing on this interface is reachable from HTTP or WebSocket.
    let mut input = io::stdin().lock().lines();
    let header = input.next().transpose()?.ok_or_else(|| invalid("missing private channel credentials"))?;
    let (port, key) = credentials(&header)?;
    let binding = Binding::read(&mut input)?;
    let mut device = Device::connect(port, &key)?;
    let mut output = io::stdout().lock();
    while let Some(request) = input.next().transpose()? {
        if request != "sample" {
            return Err(invalid("invalid command"));
        }
        write_sample(&mut output, sample(&mut device, &binding))?;
        output.flush()?;
    }
    Ok(())
}

fn write_sample(output: &mut impl Write, sample: io::Result<String>) -> io::Result<()> {
    match sample {
        Ok(value) => writeln!(output, "{value}"),
        Err(error) if error.kind() == io::ErrorKind::InvalidData => {
            let detail = context::json_string(&error.to_string());
            writeln!(output, "{{\"error\":\"binding_invalid\",\"detail\":{detail}}}")
        }
        Err(error) => Err(error),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejected_sample_preserves_error_identity_and_diagnostic_text() {
        let mut output = Vec::new();
        let reason = "test \"invalid\" field";
        write_sample(&mut output, Err(invalid(reason))).unwrap();
        assert_eq!(String::from_utf8(output).unwrap(),
                   format!("{{\"error\":\"binding_invalid\",\"detail\":{}}}\n", context::json_string(reason)));
    }

    #[test]
    fn fatal_io_stays_fatal_without_emitting_a_sample() {
        let mut output = Vec::new();
        let error = io::Error::new(io::ErrorKind::BrokenPipe, "fixture closed");
        assert_eq!(write_sample(&mut output, Err(error)).unwrap_err().kind(), io::ErrorKind::BrokenPipe);
        assert!(output.is_empty());
    }
}
