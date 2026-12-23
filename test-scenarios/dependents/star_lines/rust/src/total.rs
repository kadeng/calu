use crate::step::step;

pub fn add(total: &mut i32) {
    *total += step(3);
}

pub fn clear(total: &mut &mut i32) {
    **total = step(0);
}

pub fn noted() {
    /*
     * step is not called here.
     ** step is not called here either.
     */
}
