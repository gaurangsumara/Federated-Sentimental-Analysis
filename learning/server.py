from typing import List
import flwr as fl
from flask import Flask, request, jsonify
import torch
import torch.nn as nn
import pickle
from transformers import BertTokenizer
import numpy as np
from threading import Thread

# Model definition (same as in client.py)
class SentimentLSTM(nn.Module):
    def __init__(self, input_dim, hidden_dim, output_dim, n_layers):
        super(SentimentLSTM, self).__init__()
        self.embedding = nn.Embedding(input_dim, hidden_dim)
        self.lstm = nn.LSTM(hidden_dim, hidden_dim, n_layers, batch_first=True)
        self.fc = nn.Linear(hidden_dim + 100, output_dim)  # Adjust the TF-IDF feature size as needed

    def forward(self, input_ids, attention_mask, tfidf_vector):
        embedded = self.embedding(input_ids)
        packed_embedded = nn.utils.rnn.pack_padded_sequence(
            embedded, attention_mask.sum(dim=1).cpu(), batch_first=True, enforce_sorted=False)
        packed_output, (hidden, cell) = self.lstm(packed_embedded)
        lstm_out, _ = nn.utils.rnn.pad_packed_sequence(packed_output, batch_first=True)
        
        # Using the last hidden state
        hidden = hidden[-1]  # Get the last layer's hidden state

        combined = torch.cat((hidden, tfidf_vector), dim=1)
        output = self.fc(combined)
        return output

# Initialize Flask app for prediction endpoint
app = Flask(__name__)

# Load the TF-IDF vectorizer
with open("/learning/trainedmodel/vec.pkl", "rb") as f:
    tfidf_vectorizer = pickle.load(f)

# Global model variable
global_model = None
model_iterations = {}
current_iteration = 0

@app.route('/')
def home():
    return "/learning/templates/index.html"

@app.route('/predict', methods=['POST'])
def predict():
    global current_iteration, model_iterations, global_model
    data = request.json
    text = data['text']

    tokenizer = BertTokenizer.from_pretrained('bert-base-uncased')
    tokens = tokenizer(text, padding='max_length', max_length=128, truncation=True, return_tensors="pt")
    tfidf_vector = torch.tensor(tfidf_vectorizer.transform([text]).toarray()[0], dtype=torch.float32)

    input_ids = tokens["input_ids"]
    attention_mask = tokens["attention_mask"]

    with torch.no_grad():
        output = global_model(input_ids, attention_mask, tfidf_vector.unsqueeze(0))
        sentiment_value = torch.argmax(output).item()

    sentiment_map = {0: "Negative", 1: "Neutral", 2: "Positive"}
    sentiment_category = sentiment_map[sentiment_value]

    current_iteration += 1
    if text not in model_iterations:
        model_iterations[text] = []
    model_iterations[text].append(sentiment_value)

    return jsonify({"sentiment": sentiment_category, "value": sentiment_value})

@app.route('/iterations', methods=['GET'])
def get_iterations():
    return jsonify(model_iterations)

def load_global_model(weights):
    tokenizer = BertTokenizer.from_pretrained('bert-base-uncased')
    input_dim = tokenizer.vocab_size
    model = SentimentLSTM(input_dim, 128, 3, 3)  # Adjust parameters as necessary
    model.load_state_dict(weights)
    model.eval()
    return model

# Flower server strategy
class CustomStrategy(fl.server.strategy.FedAvg):
    def aggregate_fit(
        self, rnd: int, results, failures,
    ) -> List[np.ndarray]:
        global global_model
        aggregated_weights = super().aggregate_fit(rnd, results, failures)
        if aggregated_weights is not None:
            state_dict = {k: torch.tensor(v) for k, v in zip(global_model.state_dict().keys(), aggregated_weights)}
            global_model.load_state_dict(state_dict)
        return aggregated_weights

def main():
    global global_model
    tokenizer = BertTokenizer.from_pretrained('bert-base-uncased')
    input_dim = tokenizer.vocab_size  
    global_model = SentimentLSTM(input_dim, 128, 3, 3)  # Ensure this matches the client model

    strategy = CustomStrategy(
        min_available_clients=2,
        fraction_fit=0.5,
        fraction_evaluate=0.5,
        min_fit_clients=2,
        min_evaluate_clients=2
    )

    server_config = fl.server.ServerConfig(num_rounds=3)

    fl.server.start_server(
        server_address="localhost:8082",
        strategy=strategy,
        config=server_config,
        grpc_max_message_length=1000 * 1024 * 1024,
    )

if __name__ == "__main__":
    server_thread = Thread(target=main)
    server_thread.start()
    app.run(host='0.0.0.0', port=5001)
