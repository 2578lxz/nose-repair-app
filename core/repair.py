import os
import numpy as np
import pandas as pd
from typing import Callable, List

from sklearn.experimental import enable_iterative_imputer  # noqa: F401
from sklearn.impute import IterativeImputer
from sklearn.ensemble import RandomForestRegressor
from sklearn.model_selection import RandomizedSearchCV
from sklearn.multioutput import MultiOutputRegressor
import joblib

PARAM_26_NAMES: List[str] = [
    "Alar Base Width",
    "Columella Length",
    "Columella Width",
    "Interalar Distance",
    "Nasal Bridge Length",
    "Nasal Tip Projection",
    "Alar Base Width - Surface",
    "Columella Length - Surface",
    "Interalar Distance - Surface",
    "Nasal Bridge Length - Surface",
    "Nasal Tip Projection - Surface",
    "Interalar Angle",
    "Nasal Tip Angle",
    "Nasofrontal Angle",
    "Nasolabial Angle I",
    "Nasal Tip Projection: Goode (Right)",
    "Nasal Tip Projection: Goode (Left)",
    "Nasal Tip Projection: Simons",
    "Nasal Width-Length Ratio",
    "Ratio: Symmetry - Alar Base (Right) to Pronasale to Alar Base (Left)",
    "Ratio: Symmetry - Alar Base (Right) to Subnasale to Alar Base (Left)",
    "Ratio: Symmetry - Alar Base (Right) to Nasion to Alar Base (Left)",
    "Ratio: Nasion to Labiale Superios to Alar Base (Left)",
    "Ratio: Nasion to Labiale Superios to Alar Base (Right)",
    "Ratio: Nasion to Subnasale to Alar Base (Right)",
    "Ratio: Nasion to Subnasale to Alar Base (Left)",
]

def load_data(path: str) -> pd.DataFrame:
    df = pd.read_csv(path, header=None)
    df = df.apply(pd.to_numeric, errors='coerce')
    return df

def train_and_repair(train_df: pd.DataFrame, repair_df: pd.DataFrame):
    if repair_df.shape[1] < 26:
        missing = 26 - repair_df.shape[1]
        for _ in range(missing):
            repair_df[repair_df.shape[1]] = np.nan

    if train_df.shape[1] < 28:
        raise ValueError('训练集必须至少包含 28 列（前 26 列为鼻部参数，后两列为面积与体积）')

    combined = pd.concat([train_df, repair_df], ignore_index=True)

    nose_cols = list(range(26))
    av_cols = [26, 27]

    if combined.shape[1] < 28:
        for idx in range(combined.shape[1], 28):
            combined[idx] = np.nan
    combined = combined[sorted(combined.columns)]

    imputer = IterativeImputer(
        estimator=RandomForestRegressor(n_estimators=50, random_state=0),
        initial_strategy='median',
        max_iter=5,
        random_state=0
    )
    imputed = imputer.fit_transform(combined.values)
    imputed_df = pd.DataFrame(imputed, columns=combined.columns)

    n_train = train_df.shape[0]
    nose_train = imputed_df.iloc[:n_train, nose_cols]
    av_train = imputed_df.iloc[:n_train, av_cols]
    nose_repair = imputed_df.iloc[n_train:, nose_cols]

    X = nose_train.values
    y = av_train.values

    param_dist = {
        'estimator__n_estimators': [100, 200, 300],
        'estimator__max_depth': [None, 10, 20, 30],
        'estimator__min_samples_split': [2, 5, 10]
    }
    base_rf = RandomForestRegressor(random_state=0)
    morf = MultiOutputRegressor(base_rf)
    search = RandomizedSearchCV(
        morf,
        param_distributions=param_dist,
        n_iter=10,
        cv=3,
        scoring='neg_mean_squared_error',
        random_state=0,
        n_jobs=-1
    )
    search.fit(X, y)
    best_model = search.best_estimator_

    av_preds = best_model.predict(nose_repair.values)

    repaired = pd.DataFrame(
        np.hstack([nose_repair.values, av_preds]),
        columns=[f"nose_{i}" for i in range(26)] + ["area", "volume"]
    )
    return repaired, imputer, best_model

def run_repair_job(
    train_csv_path: str,
    repair_csv_path: str,
    out_dir: str,
    progress_callback: Callable[[float, str], None] | None = None
):
    def prog(p: float, msg: str):
        if progress_callback:
            progress_callback(p, msg)

    prog(0.1, '读取数据')
    train_df = load_data(train_csv_path)
    repair_df = load_data(repair_csv_path)

    prog(0.25, '缺失值迭代填充')
    repaired_df, imputer, model = train_and_repair(train_df, repair_df)

    prog(0.8, '保存结果')
    os.makedirs(out_dir, exist_ok=True)
    repaired_csv_path = os.path.join(out_dir, 'repaired_all.csv')
    repaired_df.to_csv(repaired_csv_path, index=False, header=False)

    imputer_path = os.path.join(out_dir, 'nose_av_imputer.pkl')
    model_path = os.path.join(out_dir, 'av_predictor.pkl')
    joblib.dump(imputer, imputer_path)
    joblib.dump(model, model_path)

    prog(0.95, '清理与结束')

    return repaired_csv_path, {'imputer': imputer_path, 'model': model_path}
