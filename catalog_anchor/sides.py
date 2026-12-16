SIDES=("L","R","C")
def side_of(name: str) -> str:
    parts=name.replace("-","_").split("_")
    for p in parts:
        if p.upper() in SIDES:
            return p.upper()
    return "C"
def flip(name: str) -> str:
    s=side_of(name)
    if s=="L": return name.replace("L","R",1).replace("_L_","_R_")
    if s=="R": return name.replace("R","L",1).replace("_R_","_L_")
    return name
