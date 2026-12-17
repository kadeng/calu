use std::str::FromStr;
struct Config(u32);
impl Default for Config {
    fn default() -> Self { Config(2) }
}
impl From<u32> for Config {
    fn from(v: u32) -> Self { Config(v) }
}
impl FromStr for Config {
    type Err = ();
    fn from_str(_s: &str) -> Result<Self, Self::Err> { Ok(Config(1)) }
}
fn boot() -> Config { Config::default() }
fn wrap(n: u32) -> Config { Config::from(n) }
fn parse(s: &str) -> Result<Config, ()> { Config::from_str(s) }
