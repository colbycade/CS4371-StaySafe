import pandas as pd
from pathlib import Path
from src.config import OUTPUT_DIR


NB_MO = OUTPUT_DIR / "neighbourhood_month.parquet"
df = pd.read_parquet(NB_MO)

