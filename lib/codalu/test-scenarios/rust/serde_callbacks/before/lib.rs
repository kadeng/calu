fn one() -> i32 { 1 }
fn skip() {}
fn write() {}
fn read() {}
mod wire { pub fn serialize() {} pub fn deserialize() {} }
#[derive(Serialize, Deserialize)]
struct Config {
    #[serde(default = "one", skip_serializing_if = "skip")]
    retries: i32,
    #[serde(serialize_with = "write", deserialize_with = "read")]
    id: String,
    #[serde(with = "wire")]
    data: Vec<u8>,
    #[serde(rename = "one")]
    label: String,
}
#[derive(Deserialize)]
enum Mode { Custom { #[serde(default = "one")] attempts: i32 } }
