mod model;
use model::Status;
use model::Other;
use model::Status::Active as A;
fn use_unit() -> Status { Status::Active }
fn use_tuple() -> Status { Status::Done(1) }
fn use_struct() -> Status { Status::Failed { code: 2 } }
fn use_alias() -> Status { A }
fn use_other() -> Other { Other::Active }
fn use_method() -> bool {
    let s = Status::Active;
    s.is_ok()
}
