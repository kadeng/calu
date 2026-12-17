import native
import legacy_ext
def read_write(cfg, opts):
    a = cfg.timeout
    cfg.max_retries = 5
    b = opts.ro
    opts.val = 9
    opts.ro = 1
    return (a, b)
