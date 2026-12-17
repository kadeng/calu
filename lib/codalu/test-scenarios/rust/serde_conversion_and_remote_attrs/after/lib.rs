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
