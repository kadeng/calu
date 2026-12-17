from native import Id
def get_node_id(): return 1
def caller():
    fn_ref = get_node_id
    return fn_ref()
