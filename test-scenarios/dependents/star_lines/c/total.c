int step(int n);

void put(int *p) {
    *p = step(3);
}

void noted(void) {
    /*
     * step is not called here.
     */
}
