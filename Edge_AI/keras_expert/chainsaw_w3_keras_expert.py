import tensorflow as tf
import numpy as np
from tensorflow.keras.models import Sequential
from tensorflow.keras.layers import Dense, InputLayer, Dropout, Conv1D, Conv2D, Flatten, Reshape, MaxPooling1D, MaxPooling2D, AveragePooling2D, BatchNormalization, Permute, ReLU, Softmax, Activation
from tensorflow.keras.optimizers.legacy import Adam

# SylvaEcho chainsaw detector, run W3: 3 s window (same recordings and same code as C2), 2 classes (chainsaw / other), class weights, mild SpecAugment
y_counts = np.sum(np.stack([y.numpy() for _, y in train_dataset]), axis=0)
class_weight = {i: float(np.sum(y_counts) / (len(y_counts) * c)) for i, c in enumerate(y_counts)}
print('class counts', y_counts.tolist(), 'class weights', class_weight)

sa = SpecAugment(spectrogram_shape=[int(input_length / 40), 40], mF_num_freq_masks=2, F_freq_mask_max_consecutive=4, mT_num_time_masks=2, T_time_mask_max_consecutive=5, enable_time_warp=False, W_time_warp_max_distance=6, mask_with_mean=False)
train_dataset = train_dataset.map(sa.mapper(), num_parallel_calls=tf.data.AUTOTUNE)

EPOCHS = 40
LEARNING_RATE = 0.001
ENSURE_DETERMINISM = args.ensure_determinism
BATCH_SIZE = args.batch_size or 32
train_dataset = train_dataset if ENSURE_DETERMINISM else train_dataset.shuffle(buffer_size=BATCH_SIZE*4)
train_dataset = train_dataset.batch(BATCH_SIZE, drop_remainder=False)
validation_dataset = validation_dataset.batch(BATCH_SIZE, drop_remainder=False)

columns = 40
rows = int(input_length / columns)
model = Sequential()
model.add(Reshape((rows, columns, 1), input_shape=(input_length, )))
model.add(Conv2D(16, kernel_size=3, padding='same', use_bias=False))
model.add(BatchNormalization())
model.add(ReLU())
model.add(MaxPooling2D(pool_size=2, strides=2, padding='same'))
model.add(Conv2D(32, kernel_size=3, padding='same', use_bias=False))
model.add(BatchNormalization())
model.add(ReLU())
model.add(MaxPooling2D(pool_size=2, strides=2, padding='same'))
model.add(Conv2D(64, kernel_size=3, padding='same', use_bias=False))
model.add(BatchNormalization())
model.add(ReLU())
model.add(MaxPooling2D(pool_size=2, strides=2, padding='same'))
model.add(Dropout(0.3))
model.add(Flatten())
model.add(Dense(classes, name='y_pred', activation='softmax'))

opt = Adam(learning_rate=LEARNING_RATE, beta_1=0.9, beta_2=0.999)
callbacks.append(BatchLoggerCallback(BATCH_SIZE, train_sample_count, epochs=EPOCHS, ensure_determinism=ENSURE_DETERMINISM))
model.compile(loss='categorical_crossentropy', optimizer=opt, metrics=['accuracy'])
model.fit(train_dataset, epochs=EPOCHS, validation_data=validation_dataset, verbose=2, callbacks=callbacks, class_weight=class_weight)

disable_per_channel_quantization = False
