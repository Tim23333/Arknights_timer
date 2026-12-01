use std::io::{self, BufReader, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::Duration;

const PACKED_READ: u64 = 0xffff_ffff_ffff_fffe;
const GUARDED_READ: u64 = 0xffff_ffff_ffff_fffa;
pub(crate) const MAX_BATCH_REQUESTS: usize = 128;

pub fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

pub struct Device(BufReader<TcpStream>);

pub fn credentials(header: &str) -> io::Result<(u16, [u8; 32])> {
    let (port, secret) = header.split_once(' ').ok_or_else(|| invalid("missing private channel credentials"))?;
    let port = port.parse::<u16>().ok().filter(|port| *port != 0).ok_or_else(|| invalid("invalid port"))?;
    if secret.len() != 64 || !secret.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(invalid("invalid private channel credentials"));
    }
    let mut key = [0; 32];
    for (index, byte) in key.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&secret[2 * index..2 * index + 2], 16)
            .map_err(|_| invalid("invalid private channel credentials"))?;
    }
    Ok((port, key))
}

impl Device {
    pub fn connect(port: u16, key: &[u8; 32]) -> io::Result<Self> {
        let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
        let timeout = Duration::from_secs(2);
        let mut socket = TcpStream::connect_timeout(&addr, timeout)?;
        socket.set_read_timeout(Some(timeout))?;
        socket.set_write_timeout(Some(timeout))?;
        socket.set_nodelay(true)?;
        socket.write_all(key)?;
        let mut banner = [0; 8];
        socket.read_exact(&mut banner)?;
        if &banner != b"AKMSRV5\n" {
            return Err(invalid("memsrv v5 handshake"));
        }
        // Lengths and payload blocks in a reply can share a socket read.
        Ok(Self(BufReader::new(socket)))
    }

    pub fn read(&mut self, requests: &[(u64, usize)]) -> io::Result<Vec<Option<Vec<u8>>>> {
        if requests.is_empty() {
            return Ok(Vec::new());
        }
        if requests.len() > MAX_BATCH_REQUESTS || requests.iter().any(|&(addr, size)|
            addr < 0x10000 || !(1..=4096).contains(&size) || addr.checked_add(size as u64).is_none()
        ) {
            return Err(invalid("read budget"));
        }
        let mut packet = Vec::with_capacity(16 + requests.len() * 16);
        packet.extend(PACKED_READ.to_le_bytes());
        packet.extend((requests.len() as u64).to_le_bytes());
        for &(addr, size) in requests {
            packet.extend(addr.to_le_bytes());
            packet.extend((size as u64).to_le_bytes());
        }
        self.0.get_mut().write_all(&packet)?;
        read_reply(&mut self.0, requests)
    }

    pub fn guarded_clock(&mut self, frame: u64, clock: u64) -> io::Result<(u64, i64)> {
        let mut packet = Vec::with_capacity(64);
        for word in [GUARDED_READ, 1, frame] {
            packet.extend(word.to_le_bytes());
        }
        packet.extend(4u32.to_le_bytes());
        packet.extend(3u32.to_le_bytes());
        for word in [0u64, clock, 0, 8] {
            packet.extend(word.to_le_bytes());
        }
        self.0.get_mut().write_all(&packet)?;
        let mut guard = [0; 24];
        self.0.read_exact(&mut guard)?;
        let word = |i| u64::from_le_bytes(guard[i..i + 8].try_into().expect("guard header"));
        let mut blocks = read_reply(&mut self.0, &[(clock, 8)])?;
        let start = word(8);
        if !(1..=3).contains(&word(0)) || start == u64::MAX || start != word(16) {
            return Err(invalid("frame guard rejected"));
        }
        let block = blocks.remove(0).ok_or_else(|| invalid("clock unavailable"))?;
        let ticks = i64::from_le_bytes(block.try_into().expect("clock block length"));
        if ticks < 0 {
            return Err(invalid("bad clock sample"));
        }
        Ok((start, ticks))
    }
}

fn read_reply(input: &mut impl Read, requests: &[(u64, usize)]) -> io::Result<Vec<Option<Vec<u8>>>> {
    let number = |input: &mut dyn Read| -> io::Result<i64> {
        let mut bytes = [0; 8];
        input.read_exact(&mut bytes)?;
        Ok(i64::from_le_bytes(bytes))
    };
    // A malformed header leaves unread bytes on this stream. End the channel
    // so the parent reconnects instead of treating them as the next sample.
    if number(input)? != requests.len() as i64 {
        return Err(io::Error::new(io::ErrorKind::ConnectionAborted, "packed response count"));
    }
    let lengths = requests.iter().map(|&(_, expected)| {
        let actual = number(input)?;
        if actual < -1 || actual > expected as i64 {
            return Err(io::Error::new(io::ErrorKind::ConnectionAborted, "packed response length"));
        }
        Ok(actual.max(0) as usize)
    }).collect::<io::Result<Vec<_>>>()?;
    lengths.into_iter().zip(requests).map(|(size, &(_, expected))| {
        let mut data = vec![0; size];
        input.read_exact(&mut data)?;
        Ok((size == expected).then_some(data))
    }).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn packed_reply_distinguishes_missing_short_and_valid_zero() {
        let mut reply = [3i64, 1, -1, 1].into_iter().flat_map(i64::to_le_bytes).collect::<Vec<_>>();
        reply.extend([0, 8]);
        assert_eq!(read_reply(&mut &reply[..], &[(1, 1), (2, 1), (3, 2)]).unwrap(),
                   vec![Some(vec![0]), None, None]);
    }

    #[test]
    fn malformed_reply_ends_the_channel_without_publishing_a_binding_failure() {
        for header in [[2i64, 0], [1, -2], [1, i64::MAX]] {
            let bytes = header.into_iter().flat_map(i64::to_le_bytes).collect::<Vec<_>>();
            let error = read_reply(&mut &bytes[..], &[(1, 8)]).unwrap_err();
            let mut output = Vec::new();
            let fatal = crate::write_sample(&mut output, Err(error)).unwrap_err();
            assert_eq!(fatal.kind(), io::ErrorKind::ConnectionAborted);
            assert!(output.is_empty());
        }
    }
}
