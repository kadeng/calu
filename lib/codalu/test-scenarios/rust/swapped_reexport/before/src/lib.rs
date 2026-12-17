mod local;
mod remote;
pub mod facade;
use facade::publish as send;
pub fn backup() { send() }
