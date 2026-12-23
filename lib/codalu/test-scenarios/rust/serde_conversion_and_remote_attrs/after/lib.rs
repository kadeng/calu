struct RawConfig { v: u64 }
struct TryConfig { v: u32 }
struct OutConfig { v: u32 }
struct RemoteConfig { v: u32 }
#[derive(Serialize, Deserialize)]
#[serde(from = "RawConfig", into = "OutConfig")]
struct Wrapper {
    #[serde(rename = "RawConfig")]
    value: u32,
}
#[derive(Deserialize)]
#[serde(try_from = "TryConfig")]
struct Checked { value: u32 }
#[derive(Serialize, Deserialize)]
#[serde(remote = "RemoteConfig")]
struct Mirror { value: u32 }
fn secs(d: &RemoteConfig) -> u32 { d.v }
fn two() -> u32 { 1 + 1 }
fn three() -> u32 { 3 }
fn unused() -> u32 { 4 }
#[derive(Serialize, Deserialize)]
#[cfg_attr(feature = "remote", serde(remote = "RemoteConfig"))]
struct Conditional {
    #[serde(getter = "secs")]
    a: u32,
    #[cfg_attr(feature = "x", serde(rename = "unused", default = "two"))]
    b: u32,
    #[cfg_attr(all(unix, feature = "x"), cfg_attr(true, serde(default = "three")))]
    c: u32,
    #[cfg_attr(feature = "x", doc = "unused")]
    d: u32,
}
